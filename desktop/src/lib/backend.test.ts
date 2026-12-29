import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  backend,
  bytesToBase64,
  makeId,
  normalizeMessage,
  normalizeStudyState,
  normalizeUsage,
  type WireEvent,
} from './backend';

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
    await expect(backend.studyAction('add_subject', { name: 'Maths', folder: 'notes' })).rejects.toMatchObject({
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

  it('keeps additive eval timing fields and drops invalid telemetry', () => {
    expect(
      normalizeUsage({
        prompt_tokens: 100,
        completion_tokens: 20,
        context_limit: 1000,
        eval_duration_ms: 500,
        prompt_eval_duration_ms: 250,
        tokens_per_second: 40.0,
        duration_ms: 1500,
        model_calls: 2,
        tool_rounds: 1,
        tool_calls: 2,
        cache_hits: 3,
      }),
    ).toMatchObject({
      eval_duration_ms: 500,
      prompt_eval_duration_ms: 250,
      tokens_per_second: 40.0,
      duration_ms: 1500,
      model_calls: 2,
      tool_rounds: 1,
      tool_calls: 2,
      cache_hits: 3,
    });

    const invalid = normalizeUsage({
      prompt_tokens: 100,
      completion_tokens: 20,
      context_limit: 1000,
      eval_duration_ms: -1,
      prompt_eval_duration_ms: Number.NaN,
      tokens_per_second: 'fast',
      duration_ms: -1,
      model_calls: 1.5,
      tool_rounds: true,
      tool_calls: Number.NaN,
      cache_hits: 'many',
    });
    expect(invalid).not.toBeNull();
    expect(invalid).not.toHaveProperty('eval_duration_ms');
    expect(invalid).not.toHaveProperty('prompt_eval_duration_ms');
    expect(invalid).not.toHaveProperty('tokens_per_second');
    expect(invalid).not.toHaveProperty('duration_ms');
    expect(invalid).not.toHaveProperty('model_calls');
    expect(invalid).not.toHaveProperty('tool_rounds');
    expect(invalid).not.toHaveProperty('tool_calls');
    expect(invalid).not.toHaveProperty('cache_hits');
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

describe('conversation rename/export/import (browser mock)', () => {
  it('renames a conversation and rejects unknown ids', async () => {
    const created = await backend.createConversation('Rename me', 'parth');
    const renamed = await backend.renameConversation(created.id, '  Renamed mock  ');
    expect(renamed.title).toBe('Renamed mock');
    const listed = await backend.listConversations();
    expect(listed.find((c) => c.id === created.id)?.title).toBe('Renamed mock');

    await expect(backend.renameConversation(created.id, '   ')).resolves.toMatchObject({
      title: 'New conversation',
    });
    await expect(backend.renameConversation('missing', 'Nope')).rejects.toMatchObject({
      code: 'conversation_not_found',
    });
  });

  it('exports conversations and imports copies with portable message state', async () => {
    const created = await backend.createConversation('Export me', 'nala');
    const exported = await backend.exportConversations();
    expect(exported.version).toBe(1);
    expect(typeof exported.exported_at).toBe('number');
    expect(exported.conversations.some((c) => c.id === created.id)).toBe(true);

    const result = await backend.importConversations({
      version: 1,
      conversations: [
        {
          id: 'ignored-id',
          title: '  Imported preview  ',
          agent: 'nala',
          created_at: 100,
          updated_at: 200,
          messages: [
            {
              id: 'old-u',
              role: 'user',
              content: 'hello',
              status: 'done',
              attachments: [{ id: 'img-1', kind: 'image', name: 'a.png' }],
              created_at: 101,
            },
            {
              id: 'old-a',
              role: 'assistant',
              content: 'partial',
              status: 'streaming',
              attachments: [],
              created_at: 102,
              usage: {
                prompt_tokens: 10,
                completion_tokens: 5,
                context_limit: 1000,
                remaining_tokens: 990,
                percent: 1,
                estimated: false,
              },
            },
            {
              id: 'old-empty',
              role: 'assistant',
              content: '',
              status: 'streaming',
              attachments: [],
              created_at: 103,
            },
          ],
        },
      ],
    });
    expect(result.ok).toBe(true);
    expect(result.imported).toBe(1);
    const imported = result.conversations[0];
    expect(imported.id).not.toBe('ignored-id');
    expect(imported.title).toBe('Imported preview');
    expect(imported.agent).toBe('nala');
    expect(imported.messages).toHaveLength(3);
    expect(imported.messages[0].attachments[0]).toEqual({
      id: 'img-1',
      kind: 'image',
      name: 'a.png',
    });
    // Streaming history is settled honestly; stale formats never render spinners.
    expect(imported.messages[1].status).toBe('done');
    expect(imported.messages[1].usage?.remaining_tokens).toBe(990);
    expect(imported.messages[2].status).toBe('error');
    expect(imported.messages[2].error).toBeTruthy();
    const page = await backend.listMessages(imported.id);
    expect(page.messages.map((m) => m.content)).toEqual(['hello', 'partial', '']);
  });
});

describe('base64 encoding', () => {
  it('round-trips large payloads in bounded chunks without argument spread', () => {
    const bytes = new Uint8Array(0x8000 * 3 + 5);
    for (let index = 0; index < bytes.length; index += 1) {
      bytes[index] = (index * 31 + 17) & 0xff;
    }
    const fromCharCode = vi.spyOn(String, 'fromCharCode');
    const btoaSpy = vi.spyOn(globalThis, 'btoa');
    try {
      const encoded = bytesToBase64(bytes);
      expect(encoded.length).toBe(Math.ceil(bytes.length / 3) * 4);
      const decoded = Uint8Array.from(atob(encoded), (char) => char.charCodeAt(0));
      expect(decoded).toEqual(bytes);
      expect(
        Math.max(...fromCharCode.mock.calls.map((args) => args.length)),
      ).toBeLessThanOrEqual(1024);
      expect(
        Math.max(...btoaSpy.mock.calls.map((args) => String(args[0]).length)),
      ).toBeLessThanOrEqual(0x8000);
      expect(bytesToBase64(new Uint8Array())).toBe('');
    } finally {
      fromCharCode.mockRestore();
      btoaSpy.mockRestore();
    }
  });
});

describe('normalizeStudyState workspaces', () => {
  it('keeps folder-linked subjects and unit subchats, dropping invalid rows', () => {
    const state = normalizeStudyState({
      ok: true,
      subjects: [
        {
          id: 'study-1',
          name: 'Maths',
          folder: 'C:/Maths',
          folder_exists: true,
          created_at: 10,
          updated_at: 20,
          units: [
            {
              id: 'unit-1',
              title: 'Unit 5',
              file: 'C:/Maths/unit5.txt',
              file_exists: true,
              conversation_id: 'conv-1',
              created_at: 11,
              updated_at: 12,
            },
            { id: 'unit-bad', title: 'No conversation', conversation_id: '' },
          ],
        },
        { id: '', name: 'Broken', folder: 'C:/x' },
        { id: 'study-2', name: 'Missing folder', folder: '' },
      ],
    });
    expect(state.ok).toBe(true);
    expect(state.subjects).toHaveLength(1);
    expect(state.subjects[0]).toMatchObject({
      id: 'study-1',
      name: 'Maths',
      folder: 'C:/Maths',
      folder_exists: true,
    });
    expect(state.subjects[0].units).toEqual([
      {
        id: 'unit-1',
        title: 'Unit 5',
        file: 'C:/Maths/unit5.txt',
        file_exists: true,
        conversation_id: 'conv-1',
        created_at: 11,
        updated_at: 12,
      },
    ]);
  });

  it('returns an empty list for legacy or malformed responses', () => {
    const legacy = normalizeStudyState({ subjects: [], status: 'idle' });
    expect(legacy.subjects).toEqual([]);
    expect(normalizeStudyState(null).subjects).toEqual([]);
  });
});
