import { invoke } from '@tauri-apps/api/core';
import { listen } from '@tauri-apps/api/event';
import type { AgentId } from './agents';

export type MessageRole = 'user' | 'assistant' | 'system';
export type MessageStatus = 'done' | 'streaming' | 'error';
export type ConnectionStatus = 'loading' | 'ready' | 'error';

export interface Attachment {
  id: string;
  kind: string;
  name: string;
}

export interface Message {
  id: string;
  role: MessageRole;
  content: string;
  status: MessageStatus;
  attachments: Attachment[];
  created_at: number;
}

export interface Conversation {
  id: string;
  title: string;
  agent: AgentId;
  messages: Message[];
  created_at: number;
  updated_at: number;
}

export interface StreamDelta {
  messageId: string;
  text: string;
}

export interface StreamDone {
  messageId: string;
  reply: string;
}

export interface SendMessageInput {
  conversationId: string;
  text: string;
  userMessageId: string;
  assistantMessageId: string;
}

/**
 * The replaceable boundary between the desktop UI and a reasoning runtime.
 *
 * Today both implementations are development mocks:
 *  - `tauri`: calls the Rust commands in `src-tauri/src/backend.rs`
 *  - `browser`: an in-page mock used only when previewing the UI in a browser
 *
 * A real PARTH/NALA HTTP/SSE adapter can implement this same interface later.
 */
export interface BackendAdapter {
  readonly kind: 'tauri' | 'browser';
  readonly transportLabel: string;
  listConversations(): Promise<Conversation[]>;
  createConversation(title: string, agent: AgentId): Promise<Conversation>;
  sendMessage(input: SendMessageInput): Promise<Message>;
  onDelta(handler: (event: StreamDelta) => void): Promise<() => void>;
  onDone(handler: (event: StreamDone) => void): Promise<() => void>;
}

function isTauriRuntime(): boolean {
  return (
    typeof window !== 'undefined' &&
    ('__TAURI_INTERNALS__' in window || '__TAURI__' in window)
  );
}

// ---------------------------------------------------------------------------
// Tauri adapter — bridges to the Rust development mock commands/events.
// ---------------------------------------------------------------------------

function createTauriAdapter(): BackendAdapter {
  return {
    kind: 'tauri',
    transportLabel: 'Tauri command bridge',

    async listConversations() {
      return invoke<Conversation[]>('conversations_list');
    },

    async createConversation(title, agent) {
      return invoke<Conversation>('conversation_create', { title, agent });
    },

    async sendMessage({ conversationId, text, userMessageId, assistantMessageId }) {
      return invoke<Message>('message_send', {
        conversationId,
        text,
        userMessageId,
        assistantMessageId,
      });
    },

    async onDelta(handler) {
      return listen<StreamDelta>('stream-delta', (event) => handler(event.payload));
    },

    async onDone(handler) {
      return listen<StreamDone>('stream-done', (event) => handler(event.payload));
    },
  };
}

// ---------------------------------------------------------------------------
// Browser preview adapter — mirrors the Rust mock so the UI can be previewed
// and tested in a plain browser. Never used inside the Tauri desktop shell.
// ---------------------------------------------------------------------------

function mockReply(agent: AgentId, prompt: string): string {
  const name = agent === 'nala' ? 'NALA' : 'PARTH';
  const snippet = prompt.split(/\s+/).filter(Boolean).join(' ').slice(0, 120);
  return [
    `Here's a **mock reply from ${name}** to your message:`,
    '',
    `> ${snippet}`,
    '',
    `This response comes from YUKTEVA's built-in development adapter, so no model was called and nothing left your machine. When the real ${name} runtime is connected over HTTP/SSE, its answers will stream into this same view.`,
    '',
    '```ts',
    '// development adapter — clearly labeled, never presented as real',
    'const runtime = "mock";',
    'export const ready = runtime !== "real";',
    '```',
    '',
    '- **Streaming** works end to end',
    '- **Markdown and code** render with copy support',
    '- **Errors** surface honestly instead of faking success',
  ].join('\n');
}

function createBrowserAdapter(): BackendAdapter {
  const now = Math.floor(Date.now() / 1000);
  const deltaHandlers = new Set<(event: StreamDelta) => void>();
  const doneHandlers = new Set<(event: StreamDone) => void>();

  const conversations = new Map<string, Conversation>();

  const seed: Conversation[] = [
    {
      id: 'conv-browser-arch',
      title: 'System architecture',
      agent: 'parth',
      created_at: now - 420,
      updated_at: now - 400,
      messages: [
        {
          id: 'u-b-1',
          role: 'user',
          content: 'Summarize the architecture notes and how PARTH and NALA fit together.',
          status: 'done',
          attachments: [],
          created_at: now - 420,
        },
        {
          id: 'a-b-1',
          role: 'assistant',
          content: [
            '## Three cooperating layers',
            '',
            'YUKTEVA is split into **three layers**, each with a clear boundary:',
            '',
            '1. **Interface** — the Tauri desktop shell, built with React and a light Rust core',
            '2. **Orchestration** — `PARTH` for reasoning and research, `NALA` for engineering and tools',
            '3. **Runtime** — adapters for models, tools, and explicit approvals',
            '',
            '```ts',
            'type AgentId = "parth" | "nala";',
            '',
            'export function route(task: Task): AgentId {',
            '  return task.kind === "research" ? "parth" : "nala";',
            '}',
            '```',
            '',
            '> The desktop shell only talks to a replaceable backend boundary, so the development mock can be swapped for a real HTTP/SSE runtime without touching the UI.',
            '',
            '- **PARTH** keeps a calm, research-first voice with gold accents',
            '- **NALA** works close to code and tools with teal accents',
            '- Tool calls never run silently — every action needs approval',
          ].join('\n'),
          status: 'done',
          attachments: [],
          created_at: now - 400,
        },
      ],
    },
    {
      id: 'conv-browser-build',
      title: 'Windows release pipeline',
      agent: 'nala',
      created_at: now - 960,
      updated_at: now - 940,
      messages: [
        {
          id: 'u-b-2',
          role: 'user',
          content: 'How should we ship the Windows installer for YUKTEVA?',
          status: 'done',
          attachments: [],
          created_at: now - 960,
        },
        {
          id: 'a-b-2',
          role: 'assistant',
          content: [
            'Use the Tauri bundler with the **NSIS** target and keep the build reproducible:',
            '',
            '```powershell',
            '# from desktop/src-tauri',
            'cargo tauri build',
            '```',
            '',
            'The output lands in `src-tauri/target/release/bundle/`:',
            '',
            '- `nsis/YUKTEVA_1.0.0_x64-setup.exe` — per-user installer, no admin prompt',
            '- `yukteva.exe` — the standalone binary',
            '',
            'Before tagging a release, build with `--debug` first to confirm the frontend is embedded and the app boots with no dev server running.',
          ].join('\n'),
          status: 'done',
          attachments: [],
          created_at: now - 940,
        },
      ],
    },
  ];

  for (const conversation of seed) conversations.set(conversation.id, conversation);

  const emitDone = (messageId: string, reply: string) => {
    for (const conversation of conversations.values()) {
      const target = conversation.messages.find((m) => m.id === messageId);
      if (target) {
        target.content = reply;
        target.status = 'done';
        conversation.updated_at = Math.floor(Date.now() / 1000);
      }
    }
    for (const handler of [...doneHandlers]) handler({ messageId, reply });
  };

  return {
    kind: 'browser',
    transportLabel: 'Browser preview adapter',

    async listConversations() {
      return [...conversations.values()]
        .map((c) => ({ ...c, messages: c.messages.map((m) => ({ ...m })) }))
        .sort((a, b) => b.updated_at - a.updated_at);
    },

    async createConversation(title, agent) {
      const timestamp = Math.floor(Date.now() / 1000);
      const conversation: Conversation = {
        id: `conv-browser-${timestamp}-${Math.random().toString(36).slice(2, 8)}`,
        title: title.trim() || 'New conversation',
        agent,
        messages: [],
        created_at: timestamp,
        updated_at: timestamp,
      };
      conversations.set(conversation.id, conversation);
      return { ...conversation, messages: [] };
    },

    async sendMessage({ conversationId, text, userMessageId, assistantMessageId }) {
      const conversation = conversations.get(conversationId);
      if (!conversation) throw new Error('Conversation not found');

      const timestamp = Math.floor(Date.now() / 1000);
      const trimmed = text.trim();
      const userMessage: Message = {
        id: userMessageId,
        role: 'user',
        content: trimmed,
        status: 'done',
        attachments: [],
        created_at: timestamp,
      };
      const assistantMessage: Message = {
        id: assistantMessageId,
        role: 'assistant',
        content: '',
        status: 'streaming',
        attachments: [],
        created_at: timestamp + 1,
      };

      conversation.messages.push(userMessage, assistantMessage);
      if (conversation.title === 'New conversation' || !conversation.title.trim()) {
        conversation.title = trimmed.slice(0, 48);
      }
      conversation.updated_at = timestamp;

      const reply = mockReply(conversation.agent, trimmed);
      const chars = Array.from(reply);
      const chunkSize = 3;
      let cursor = 0;

      const tick = () => {
        if (cursor >= chars.length) {
          emitDone(assistantMessageId, reply);
          return;
        }
        const delta = chars.slice(cursor, cursor + chunkSize).join('');
        cursor += chunkSize;
        assistantMessage.content += delta;
        conversation.updated_at = Math.floor(Date.now() / 1000);
        for (const handler of [...deltaHandlers]) {
          handler({ messageId: assistantMessageId, text: delta });
        }
        window.setTimeout(tick, 14);
      };

      window.setTimeout(tick, 220);

      return { ...assistantMessage };
    },

    async onDelta(handler) {
      deltaHandlers.add(handler);
      return () => deltaHandlers.delete(handler);
    },

    async onDone(handler) {
      doneHandlers.add(handler);
      return () => doneHandlers.delete(handler);
    },
  };
}

export const backend: BackendAdapter = isTauriRuntime()
  ? createTauriAdapter()
  : createBrowserAdapter();

export function makeId(prefix: string): string {
  try {
    if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) {
      return `${prefix}-${crypto.randomUUID()}`;
    }
  } catch {
    // Fall through to the simple unique id below.
  }
  return `${prefix}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}
