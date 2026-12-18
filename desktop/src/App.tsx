import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AGENT_ORDER, type AgentId } from './lib/agents';
import {
  backend,
  makeId,
  type ConnectionStatus,
  type Conversation,
  type Message,
  type StreamDelta,
  type StreamDone,
} from './lib/backend';
import { deriveTitle, toErrorMessage } from './lib/format';
import { useRuntimeStatus } from './lib/runtime';
import {
  readStoredTheme,
  syncNativeWindowTheme,
  THEME_STORAGE_KEY,
  type Theme,
} from './lib/theme';
import { ChatView } from './components/ChatView';
import { ConversationSidebar } from './components/ConversationSidebar';
import { NavRail } from './components/NavRail';
import { SettingsView } from './components/SettingsView';

type Section = 'chat' | 'settings';

export default function App() {
  const [theme, setTheme] = useState<Theme>(() => readStoredTheme());
  const [section, setSection] = useState<Section>('chat');
  const [activeAgent, setActiveAgent] = useState<AgentId>('parth');

  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [activeByAgent, setActiveByAgent] = useState<Record<AgentId, string | null>>({
    parth: null,
    nala: null,
  });
  const [status, setStatus] = useState<ConnectionStatus>('loading');
  const [connectionError, setConnectionError] = useState<string | null>(null);
  const [sendError, setSendError] = useState<string | null>(null);
  const runtime = useRuntimeStatus();

  const conversationsRef = useRef(conversations);
  conversationsRef.current = conversations;
  const draftsPendingRef = useRef<Set<AgentId>>(new Set());

  /* ----- Theme ---------------------------------------------------------- */
  useEffect(() => {
    const root = document.documentElement;
    root.classList.toggle('light', theme === 'light');
    root.classList.toggle('dark', theme === 'dark');
    root.style.colorScheme = theme;
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, theme);
    } catch {
      // Ignore storage failures; the theme still applies for this session.
    }
    syncNativeWindowTheme(theme);
  }, [theme]);

  /* ----- Load conversations --------------------------------------------- */
  const loadConversations = useCallback(async () => {
    setStatus('loading');
    setConnectionError(null);
    try {
      const list = await backend.listConversations();
      setConversations(list);
      setActiveByAgent((previous) => {
        const next: Record<AgentId, string | null> = {
          parth: previous.parth,
          nala: previous.nala,
        };
        for (const agent of AGENT_ORDER) {
          const owned = list
            .filter((conversation) => conversation.agent === agent)
            .sort((a, b) => b.updated_at - a.updated_at);
          const current = next[agent];
          if (!current || !owned.some((conversation) => conversation.id === current)) {
            next[agent] = owned[0]?.id ?? null;
          }
        }
        return next;
      });
      setStatus('ready');
    } catch (error) {
      setConnectionError(toErrorMessage(error));
      setStatus('error');
    }
  }, []);

  useEffect(() => {
    void loadConversations();
  }, [loadConversations]);

  /* ----- Streaming events ----------------------------------------------- */
  useEffect(() => {
    let disposed = false;
    let offDelta: (() => void) | undefined;
    let offDone: (() => void) | undefined;

    // Buffer incoming deltas and repaint the streaming message at ~25 Hz,
    // aligned to animation frames. Text still types smoothly, while markdown
    // and syntax highlighting are not re-parsed 60 times a second — that kept
    // streaming CPU and allocation churn (and memory) far too high.
    const STREAM_FLUSH_MS = 40;
    const pending = new Map<string, string>();
    let frame: number | null = null;
    let lastFlush = 0;

    const flush = () => {
      if (pending.size === 0) return;
      const batch = new Map(pending);
      pending.clear();

      setConversations((previous) => {
        let changed = false;
        const next = previous.map((conversation) => {
          const hasTarget = conversation.messages.some(
            (message) => batch.has(message.id) && message.status === 'streaming',
          );
          if (!hasTarget) return conversation;
          changed = true;
          return {
            ...conversation,
            messages: conversation.messages.map((message) => {
              if (message.status !== 'streaming') return message;
              const delta = batch.get(message.id);
              if (!delta) return message;
              return { ...message, content: message.content + delta };
            }),
          };
        });
        return changed ? next : previous;
      });
    };

    const pump = (now: number) => {
      frame = null;
      if (pending.size === 0) return;
      if (now - lastFlush < STREAM_FLUSH_MS) {
        frame = window.requestAnimationFrame(pump);
        return;
      }
      lastFlush = now;
      flush();
      if (pending.size > 0) frame = window.requestAnimationFrame(pump);
    };

    const scheduleFlush = () => {
      if (frame === null) frame = window.requestAnimationFrame(pump);
    };

    const handleDelta = (event: StreamDelta) => {
      pending.set(event.messageId, (pending.get(event.messageId) ?? '') + event.text);
      scheduleFlush();
    };

    const handleDone = (event: StreamDone) => {
      pending.delete(event.messageId);
      const now = Math.floor(Date.now() / 1000);
      setConversations((previous) =>
        previous.map((conversation) =>
          conversation.messages.some((message) => message.id === event.messageId)
            ? {
                ...conversation,
                updated_at: now,
                messages: conversation.messages.map((message) =>
                  message.id === event.messageId
                    ? { ...message, content: event.reply, status: 'done' as const }
                    : message,
                ),
              }
            : conversation,
        ),
      );
    };

    void backend.onDelta(handleDelta).then((unlisten) => {
      if (disposed) unlisten();
      else offDelta = unlisten;
    });
    void backend.onDone(handleDone).then((unlisten) => {
      if (disposed) unlisten();
      else offDone = unlisten;
    });

    return () => {
      disposed = true;
      if (frame !== null) window.cancelAnimationFrame(frame);
      pending.clear();
      offDelta?.();
      offDone?.();
    };
  }, []);

  /* ----- Sending -------------------------------------------------------- */
  const handleSend = useCallback(
    async (raw: string) => {
      const text = raw.trim();
      if (!text) return;

      const agent = activeAgent;
      const live = conversationsRef.current;
      const activeId = activeByAgent[agent];
      let conversation = activeId
        ? (live.find((item) => item.id === activeId) ?? null)
        : null;

      // Never allow two replies to overlap in the same conversation.
      if (conversation?.messages.some((message) => message.status === 'streaming')) return;

      setSendError(null);

      if (!conversation) {
        if (draftsPendingRef.current.has(agent)) return;
        draftsPendingRef.current.add(agent);
        try {
          const created = await backend.createConversation('New conversation', agent);
          conversation = created;
          setConversations((previous) => [created, ...previous]);
          setActiveByAgent((previous) => ({ ...previous, [agent]: created.id }));
        } catch (error) {
          setSendError(toErrorMessage(error));
          return;
        } finally {
          draftsPendingRef.current.delete(agent);
        }
      }

      const conversationId = conversation.id;
      const now = Math.floor(Date.now() / 1000);
      const userMessageId = makeId('u');
      const assistantMessageId = makeId('a');

      const userMessage: Message = {
        id: userMessageId,
        role: 'user',
        content: text,
        status: 'done',
        attachments: [],
        created_at: now,
      };
      const assistantMessage: Message = {
        id: assistantMessageId,
        role: 'assistant',
        content: '',
        status: 'streaming',
        attachments: [],
        created_at: now + 1,
      };

      setConversations((previous) =>
        previous.map((item) =>
          item.id === conversationId
            ? {
                ...item,
                title:
                  item.title === 'New conversation' || !item.title.trim()
                    ? deriveTitle(text)
                    : item.title,
                updated_at: now,
                messages: [...item.messages, userMessage, assistantMessage],
              }
            : item,
        ),
      );

      try {
        await backend.sendMessage({
          conversationId,
          text,
          userMessageId,
          assistantMessageId,
        });
      } catch (error) {
        const message = toErrorMessage(error);
        setSendError(message);
        setConversations((previous) =>
          previous.map((item) =>
            item.id === conversationId
              ? {
                  ...item,
                  messages: item.messages.map((entry) =>
                    entry.id === assistantMessageId
                      ? {
                          ...entry,
                          content: `Couldn't send this message: ${message}`,
                          status: 'error' as const,
                        }
                      : entry,
                  ),
                }
              : item,
          ),
        );
      }
    },
    [activeAgent, activeByAgent],
  );

  /* ----- Navigation ----------------------------------------------------- */
  const handleSelectAgent = useCallback((agent: AgentId) => {
    setActiveAgent(agent);
    setSection('chat');
    setSendError(null);
  }, []);

  const handleNewChat = useCallback(() => {
    setSection('chat');
    setSendError(null);
    setActiveByAgent((previous) => ({ ...previous, [activeAgent]: null }));
  }, [activeAgent]);

  const handleSelectConversation = useCallback(
    (id: string) => {
      setActiveByAgent((previous) => ({ ...previous, [activeAgent]: id }));
      setSendError(null);
    },
    [activeAgent],
  );

  const toggleSettings = useCallback(() => {
    setSection((previous) => (previous === 'settings' ? 'chat' : 'settings'));
  }, []);

  /* ----- Keyboard shortcuts --------------------------------------------- */
  useEffect(() => {
    const handleKeyDown = (event: globalThis.KeyboardEvent) => {
      const mod = event.ctrlKey || event.metaKey;
      const key = event.key.toLowerCase();

      if (mod && key === 'n') {
        event.preventDefault();
        handleNewChat();
        return;
      }
      if (mod && event.key === ',') {
        event.preventDefault();
        toggleSettings();
        return;
      }
      if (mod && (event.key === '1' || event.key === '2')) {
        event.preventDefault();
        handleSelectAgent(event.key === '1' ? 'parth' : 'nala');
        return;
      }
      if (event.key === 'Escape' && section === 'settings') {
        setSection('chat');
      }
    };

    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [handleNewChat, handleSelectAgent, section, toggleSettings]);

  /* ----- Derived -------------------------------------------------------- */
  const activeConversation = useMemo(() => {
    const id = activeByAgent[activeAgent];
    if (!id) return null;
    return conversations.find((conversation) => conversation.id === id) ?? null;
  }, [activeByAgent, activeAgent, conversations]);

  const agentConversations = useMemo(
    () =>
      conversations
        .filter((conversation) => conversation.agent === activeAgent)
        .sort((a, b) => b.updated_at - a.updated_at),
    [conversations, activeAgent],
  );

  return (
    <div className="flex h-screen w-screen overflow-hidden bg-bg font-sans text-ink antialiased">
      <NavRail
        activeAgent={activeAgent}
        onSelectAgent={handleSelectAgent}
        section={section}
        onToggleSettings={toggleSettings}
        theme={theme}
        onToggleTheme={() => setTheme((previous) => (previous === 'dark' ? 'light' : 'dark'))}
      />

      {section === 'chat' ? (
        <>
          <ConversationSidebar
            agent={activeAgent}
            conversations={agentConversations}
            activeId={activeConversation?.id ?? null}
            status={status}
            onSelect={handleSelectConversation}
            onNew={handleNewChat}
            onOpenSettings={() => setSection('settings')}
          />
          <ChatView
            agent={activeAgent}
            conversation={activeConversation}
            status={status}
            connectionError={connectionError}
            sendError={sendError}
            onDismissSendError={() => setSendError(null)}
            onSend={handleSend}
            onRetryConnection={() => void loadConversations()}
            onOpenSettings={() => setSection('settings')}
          />
        </>
      ) : (
        <SettingsView
          theme={theme}
          onThemeChange={setTheme}
          activeAgent={activeAgent}
          onSelectAgent={setActiveAgent}
          connectionStatus={status}
          connectionError={connectionError}
          onRetryConnection={() => void loadConversations()}
          onBack={() => setSection('chat')}
          transportLabel={backend.transportLabel}
          runtime={runtime.status}
          runtimeError={runtime.error}
          runtimeRestarting={runtime.restarting}
          runtimeSupported={runtime.supported}
          onRestartRuntime={() => void runtime.restart()}
        />
      )}
    </div>
  );
}
