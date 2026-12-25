import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AGENT_ORDER, type AgentId } from './lib/agents';
import {
  backend,
  makeId,
  type ApprovalCard,
  type Attachment,
  type ConnectionStatus,
  type Conversation,
  type ConversationExportBundle,
  type Message,
  type WireEvent,
} from './lib/backend';
import { uploadAttachmentFile } from './lib/attachments';
import { downloadConversationBundle } from './lib/conversationTransfer';
import { applyWireEvent, wireEventSeconds } from './lib/chatEvents';
import { deriveTitle, toErrorMessage } from './lib/format';
import { useRuntimeHealth, useRuntimeStatus } from './lib/runtime';
import { useRuntimeSettings } from './lib/useRuntimeSettings';
import { useStudy } from './lib/useStudy';
import { useVoice } from './lib/useVoice';
import {
  applyZoom,
  nextZoom,
  readStoredZoom,
  storeZoom,
  zoomActionForKey,
} from './lib/zoom';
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
import { StudyView } from './components/StudyView';

type Section = 'chat' | 'study' | 'settings';

interface PendingDelta {
  conversationId: string;
  messageId: string | null;
  turnId: string | null;
  text: string;
  timestamp: string;
  generation: number;
}

interface ActiveTurn {
  conversationId: string;
  messageId: string;
  agent: AgentId;
}

const STREAM_FLUSH_MS = 40;
const SIDEBAR_STORAGE_KEY = 'yukteva.sidebar.collapsed';

function readSidebarCollapsed(): boolean {
  try {
    return window.localStorage.getItem(SIDEBAR_STORAGE_KEY) === '1';
  } catch {
    return false;
  }
}

function previewFromMessages(messages: Message[]): string | null {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index];
    const content = message.content.replace(/\s+/g, ' ').trim();
    if (content) return content.slice(0, 160);
    if (message.attachments?.length) {
      return `Image: ${message.attachments[0].name}`;
    }
  }
  return null;
}

function parseEventSeq(eventId: string | null): number {
  if (!eventId) return 0;
  const separator = eventId.lastIndexOf(':');
  if (separator < 0) return 0;
  const seq = Number.parseInt(eventId.slice(separator + 1), 10);
  return Number.isFinite(seq) ? seq : 0;
}

function applyWireToConversations(
  previous: Conversation[],
  event: WireEvent,
): Conversation[] {
  let changed = false;
  const now = wireEventSeconds(event);
  const next = previous.map((conversation) => {
    if (conversation.id !== event.conversation_id) return conversation;
    const messages = applyWireEvent(conversation.messages, event);
    if (messages === conversation.messages) return conversation;
    changed = true;
    const preview = previewFromMessages(messages);
    return {
      ...conversation,
      messages,
      message_count: messages.length,
      ...(preview ? { preview } : {}),
      updated_at: Math.max(conversation.updated_at, now),
    };
  });
  return changed ? next : previous;
}

function findApproval(conversations: Conversation[], approvalId: string): ApprovalCard | null {
  for (const conversation of conversations) {
    for (const message of conversation.messages) {
      const approval = message.approvals?.find((item) => item.approval_id === approvalId);
      if (approval) return approval;
    }
  }
  return null;
}

export default function App() {
  const [theme, setTheme] = useState<Theme>(() => readStoredTheme());
  const [zoom, setZoom] = useState<number>(() => readStoredZoom());
  const [section, setSection] = useState<Section>('chat');
  const [activeAgent, setActiveAgent] = useState<AgentId>('parth');
  const [sidebarCollapsed, setSidebarCollapsed] = useState<boolean>(() =>
    readSidebarCollapsed(),
  );

  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [activeByAgent, setActiveByAgent] = useState<Record<AgentId, string | null>>({
    parth: null,
    nala: null,
  });
  const [activeStudyConversationId, setActiveStudyConversationId] = useState<string | null>(null);
  const [status, setStatus] = useState<ConnectionStatus>('loading');
  const [connectionError, setConnectionError] = useState<string | null>(null);
  const [sendError, setSendError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [hydratingIds, setHydratingIds] = useState<Set<string>>(new Set());
  const [stoppingIds, setStoppingIds] = useState<Set<string>>(new Set());

  const runtime = useRuntimeStatus();
  const runtimeHealth = useRuntimeHealth(runtime.status);
  const runtimeReady = !runtime.supported || runtime.status?.status === 'ready';

  const conversationsRef = useRef(conversations);
  conversationsRef.current = conversations;
  const activeByAgentRef = useRef(activeByAgent);
  activeByAgentRef.current = activeByAgent;
  const activeConversationIdRef = useRef<string | null>(null);
  const canStreamRef = useRef(false);
  canStreamRef.current = runtimeReady && status === 'ready';

  const hydratedRef = useRef<Set<string>>(new Set());
  const hydrationPromisesRef = useRef<Map<string, Promise<boolean>>>(new Map());
  const cursorsRef = useRef<Map<string, string | null>>(new Map());
  const lastSeqRef = useRef<Map<string, number>>(new Map());
  const reloadingRef = useRef<Set<string>>(new Set());
  const activeStreamRef = useRef<string | null>(null);
  const reconnectTimersRef = useRef<Map<string, number>>(new Map());
  const reconnectAttemptsRef = useRef<Map<string, number>>(new Map());
  const activeTurnsRef = useRef<Map<string, ActiveTurn>>(new Map());
  const turnByConversationRef = useRef<Map<string, string>>(new Map());
  const pendingCancelRef = useRef<Set<string>>(new Set());
  const draftsPendingRef = useRef<Set<AgentId>>(new Set());
  const runtimeGenerationRef = useRef(0);
  const lastRuntimeKeyRef = useRef<string | null>(null);
  const openStreamForRef = useRef<(conversationId: string) => Promise<void>>(async () => {});
  const reloadHistoryRef = useRef<(conversationId: string) => Promise<void>>(async () => {});

  const activeConversation = useMemo(() => {
    const id = section === 'study' ? activeStudyConversationId : activeByAgent[activeAgent];
    if (!id) return null;
    return conversations.find((conversation) => conversation.id === id) ?? null;
  }, [section, activeStudyConversationId, activeByAgent, activeAgent, conversations]);

  const agentConversations = useMemo(
    () =>
      conversations
        .filter((conversation) => conversation.agent === activeAgent && !conversation.study)
        .sort((a, b) => b.updated_at - a.updated_at),
    [conversations, activeAgent],
  );

  const voice = useVoice({
    enabled: status === 'ready',
    resetKey: runtime.supported
      ? `${runtime.status?.endpoint ?? ''}:${runtime.status?.pid ?? ''}:${runtime.status?.restartCount ?? 0}`
      : 'browser',
  });
  const runtimeKey = runtime.supported
    ? `${runtime.status?.endpoint ?? ''}:${runtime.status?.pid ?? ''}:${runtime.status?.restartCount ?? 0}`
    : 'browser';
  const modelSettings = useRuntimeSettings(
    section === 'settings' && status === 'ready' && runtimeReady,
    runtimeKey,
  );
  const study = useStudy(status === 'ready' && runtimeReady);
  const studyUnits = useMemo(
    () => (study.state?.subjects ?? []).flatMap((subject) => subject.units ?? []),
    [study.state],
  );
  const autoReadCandidateRef = useRef<{ conversationId: string; messageId: string } | null>(null);

  useEffect(() => {
    if (section === 'settings' && status === 'ready') void voice.refresh();
  }, [section, status, voice.refresh]);

  useEffect(() => {
    if (section !== 'study') return;
    const ids = studyUnits
      .map((unit) => unit.conversation_id)
      .filter((conversationId): conversationId is string => Boolean(conversationId));
    setActiveStudyConversationId((previous) => {
      if (previous && ids.includes(previous)) return previous;
      return ids[0] ?? null;
    });
  }, [section, studyUnits]);

  useEffect(() => {
    const candidate = autoReadCandidateRef.current;
    if (!candidate) return;
    if (!voice.autoRead) {
      autoReadCandidateRef.current = null;
      return;
    }
    if (!activeConversation || candidate.conversationId !== activeConversation.id) {
      if (activeConversation) autoReadCandidateRef.current = null;
      return;
    }
    const message = activeConversation.messages.find((entry) => entry.id === candidate.messageId);
    if (!message) return;
    if (message.status === 'error' || message.status === 'stopped') {
      autoReadCandidateRef.current = null;
      return;
    }
    if (message.status !== 'done' || !message.content.trim()) return;
    autoReadCandidateRef.current = null;
    if (!voice.status?.tts.available) return;
    void voice.speakMessage(message.id, message.content);
  }, [activeConversation, voice.autoRead, voice.speakMessage, voice.status]);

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

  useEffect(() => {
    try {
      window.localStorage.setItem(SIDEBAR_STORAGE_KEY, sidebarCollapsed ? '1' : '0');
    } catch {
      // Ignore storage failures; the sidebar still collapses for this session.
    }
  }, [sidebarCollapsed]);

  useEffect(() => {
    applyZoom(zoom);
    storeZoom(zoom);
  }, [zoom]);

  const toggleSidebar = useCallback(() => {
    setSidebarCollapsed((previous) => !previous);
  }, []);

  /* ----- Reconnect / stream helpers ------------------------------------- */
  const cancelReconnect = useCallback((conversationId: string) => {
    const timer = reconnectTimersRef.current.get(conversationId);
    if (timer !== undefined) window.clearTimeout(timer);
    reconnectTimersRef.current.delete(conversationId);
    reconnectAttemptsRef.current.delete(conversationId);
  }, []);

  const cancelAllReconnects = useCallback(() => {
    for (const timer of reconnectTimersRef.current.values()) window.clearTimeout(timer);
    reconnectTimersRef.current.clear();
    reconnectAttemptsRef.current.clear();
  }, []);

  /**
   * Drop everything tied to one runtime instance (turn ids, stream cursors,
   * in-flight hydration locks). Async callbacks capture the generation counter
   * and ignore results that land after the runtime was replaced or restarted.
   */
  const resetRuntimeScopedState = useCallback(() => {
    cancelAllReconnects();
    if (activeStreamRef.current) {
      const current = activeStreamRef.current;
      activeStreamRef.current = null;
      void backend.closeStream(current);
    }
    hydratedRef.current.clear();
    hydrationPromisesRef.current.clear();
    cursorsRef.current.clear();
    lastSeqRef.current.clear();
    reloadingRef.current.clear();
    activeTurnsRef.current.clear();
    turnByConversationRef.current.clear();
    pendingCancelRef.current.clear();
    draftsPendingRef.current.clear();
    setStoppingIds((previous) => (previous.size ? new Set() : previous));
    setHydratingIds((previous) => (previous.size ? new Set() : previous));
  }, [cancelAllReconnects]);

  const scheduleReconnect = useCallback((conversationId: string) => {
    if (reconnectTimersRef.current.has(conversationId)) return;
    const attempt = reconnectAttemptsRef.current.get(conversationId) ?? 0;
    const delay = Math.min(400 * 2 ** attempt, 8000);
    reconnectAttemptsRef.current.set(conversationId, attempt + 1);
    const timer = window.setTimeout(() => {
      reconnectTimersRef.current.delete(conversationId);
      if (!canStreamRef.current || activeConversationIdRef.current !== conversationId) return;
      void openStreamForRef.current(conversationId);
    }, delay);
    reconnectTimersRef.current.set(conversationId, timer);
  }, []);

  const openStreamFor = useCallback(
    async (conversationId: string) => {
      if (!canStreamRef.current || activeConversationIdRef.current !== conversationId) return;
      cancelReconnect(conversationId);
      activeStreamRef.current = conversationId;
      try {
        await backend.openStream(conversationId, cursorsRef.current.get(conversationId) ?? null);
      } catch (error) {
        if (activeStreamRef.current === conversationId) activeStreamRef.current = null;
        if (canStreamRef.current && activeConversationIdRef.current === conversationId) {
          setNotice(
            `Couldn't open the live conversation stream: ${toErrorMessage(error)}. Reconnecting…`,
          );
          scheduleReconnect(conversationId);
        }
      }
    },
    [cancelReconnect, scheduleReconnect],
  );
  openStreamForRef.current = openStreamFor;

  /* ----- Conversation loading / hydration ------------------------------- */
  const loadConversations = useCallback(async () => {
    const generation = runtimeGenerationRef.current;
    setStatus('loading');
    setConnectionError(null);
    try {
      const list = await backend.listConversations();
      if (runtimeGenerationRef.current !== generation) return;
      setConversations((previous) => {
        const existing = new Map(previous.map((conversation) => [conversation.id, conversation]));
        return list.map((item) => {
          const prior = existing.get(item.id);
          if (!prior) return item;
          return {
            ...item,
            messages: item.messages.length > 0 ? item.messages : prior.messages,
          };
        });
      });
      setActiveByAgent((previous) => {
        const next: Record<AgentId, string | null> = {
          parth: previous.parth,
          nala: previous.nala,
        };
        for (const agent of AGENT_ORDER) {
          const owned = list
            .filter((conversation) => conversation.agent === agent && !conversation.study)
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
      if (runtimeGenerationRef.current !== generation) return;
      setConnectionError(toErrorMessage(error));
      setStatus('error');
    }
  }, []);

  const ensureHydrated = useCallback((conversationId: string): Promise<boolean> => {
    if (hydratedRef.current.has(conversationId)) return Promise.resolve(true);
    const inFlight = hydrationPromisesRef.current.get(conversationId);
    if (inFlight) return inFlight;
    const generation = runtimeGenerationRef.current;

    const promise = (async () => {
      setHydratingIds((previous) => {
        const next = new Set(previous);
        next.add(conversationId);
        return next;
      });
      try {
        const page = await backend.listMessages(conversationId);
        if (runtimeGenerationRef.current !== generation) return false;
        setConversations((previous) =>
          previous.map((conversation) => {
            if (conversation.id !== conversationId) return conversation;
            const preview = previewFromMessages(page.messages);
            return {
              ...conversation,
              messages: page.messages,
              message_count: page.messages.length,
              ...(preview ? { preview } : {}),
            };
          }),
        );
        hydratedRef.current.add(conversationId);
        cursorsRef.current.set(conversationId, page.last_event_id);
        lastSeqRef.current.set(conversationId, parseEventSeq(page.last_event_id));
        return true;
      } catch (error) {
        if (runtimeGenerationRef.current === generation) {
          setNotice(`Couldn't load this conversation: ${toErrorMessage(error)}`);
        }
        return false;
      } finally {
        // A newer runtime generation already reset the shared hydration state;
        // touching it here could clear the new generation's in-flight load.
        if (runtimeGenerationRef.current === generation) {
          hydrationPromisesRef.current.delete(conversationId);
          setHydratingIds((previous) => {
            if (!previous.has(conversationId)) return previous;
            const next = new Set(previous);
            next.delete(conversationId);
            return next;
          });
        }
      }
    })();
    hydrationPromisesRef.current.set(conversationId, promise);
    return promise;
  }, []);

  const reloadHistory = useCallback(
    async (conversationId: string) => {
      if (reloadingRef.current.has(conversationId)) return;
      reloadingRef.current.add(conversationId);
      const generation = runtimeGenerationRef.current;
      let page: Awaited<ReturnType<typeof backend.listMessages>> | null = null;
      try {
        cancelReconnect(conversationId);
        if (activeStreamRef.current === conversationId) {
          activeStreamRef.current = null;
          await backend.closeStream(conversationId);
        }
        if (runtimeGenerationRef.current !== generation) return;
        page = await backend.listMessages(conversationId);
        if (runtimeGenerationRef.current !== generation) return;
        const nextPage = page;
        setConversations((previous) =>
          previous.map((conversation) => {
            if (conversation.id !== conversationId) return conversation;
            const preview = previewFromMessages(nextPage.messages);
            return {
              ...conversation,
              messages: nextPage.messages,
              message_count: nextPage.messages.length,
              ...(preview ? { preview } : {}),
            };
          }),
        );
        hydratedRef.current.add(conversationId);
        cursorsRef.current.set(conversationId, nextPage.last_event_id);
        lastSeqRef.current.set(conversationId, parseEventSeq(nextPage.last_event_id));
        setNotice('Conversation history was refreshed from the local journal.');
      } catch (error) {
        if (runtimeGenerationRef.current === generation) {
          setNotice(`Couldn't refresh this conversation: ${toErrorMessage(error)}`);
        }
      } finally {
        if (runtimeGenerationRef.current === generation) {
          reloadingRef.current.delete(conversationId);
        }
      }
      if (
        page &&
        runtimeGenerationRef.current === generation &&
        canStreamRef.current &&
        activeConversationIdRef.current === conversationId
      ) {
        await openStreamForRef.current(conversationId);
      }
    },
    [cancelReconnect],
  );
  reloadHistoryRef.current = reloadHistory;

  const removeStopping = useCallback((messageId: string | null) => {
    if (!messageId) return;
    setStoppingIds((previous) => {
      if (!previous.has(messageId)) return previous;
      const next = new Set(previous);
      next.delete(messageId);
      return next;
    });
  }, []);

  const setApprovalState = useCallback(
    (approvalId: string, updater: (approval: ApprovalCard) => ApprovalCard) => {
      setConversations((previous) => {
        let changed = false;
        const next = previous.map((conversation) => {
          let conversationChanged = false;
          const messages = conversation.messages.map((message) => {
            if (!message.approvals?.some((approval) => approval.approval_id === approvalId)) {
              return message;
            }
            conversationChanged = true;
            return {
              ...message,
              approvals: message.approvals.map((approval) =>
                approval.approval_id === approvalId ? updater(approval) : approval,
              ),
            };
          });
          if (!conversationChanged) return conversation;
          changed = true;
          return { ...conversation, messages };
        });
        return changed ? next : previous;
      });
    },
    [],
  );

  /* ----- Runtime lifecycle ---------------------------------------------- */
  useEffect(() => {
    if (!runtime.supported) return;
    if (!runtimeReady) {
      runtimeGenerationRef.current += 1;
      resetRuntimeScopedState();
      const state = runtime.status?.status;
      if (state === 'error' || state === 'stopped') {
        setConnectionError(
          runtime.status?.error ?? runtime.error ?? 'The local runtime is not running.',
        );
        setStatus('error');
      } else {
        setConnectionError(null);
        setStatus('loading');
      }
      return;
    }
    const key = `${runtime.status?.endpoint ?? ''}:${runtime.status?.pid ?? ''}:${
      runtime.status?.restartCount ?? 0
    }`;
    if (lastRuntimeKeyRef.current !== key) {
      lastRuntimeKeyRef.current = key;
      runtimeGenerationRef.current += 1;
      resetRuntimeScopedState();
    }
    void loadConversations();
  }, [
    runtime.supported,
    runtimeReady,
    runtime.status?.status,
    runtime.status?.endpoint,
    runtime.status?.pid,
    runtime.status?.restartCount,
    runtime.status?.error,
    runtime.error,
    loadConversations,
    resetRuntimeScopedState,
  ]);

  useEffect(() => {
    if (runtime.supported) return;
    void loadConversations();
  }, [runtime.supported, loadConversations]);

  /* ----- Runtime event stream ------------------------------------------- */
  useEffect(() => {
    let disposed = false;
    let unlisten: (() => void) | undefined;
    const pendingDeltas = new Map<string, PendingDelta>();
    let frame: number | null = null;
    let lastFlush = 0;

    const flushDeltas = () => {
      if (pendingDeltas.size === 0) return;
      const batch = Array.from(pendingDeltas.values());
      pendingDeltas.clear();
      const generation = runtimeGenerationRef.current;
      const current = batch.filter((item) => item.generation === generation);
      if (current.length === 0) return;
      setConversations((previous) => {
        let next = previous;
        for (const item of current) {
          const synthetic: WireEvent = {
            event_id: null,
            seq: null,
            conversation_id: item.conversationId,
            turn_id: item.turnId,
            type: 'message.delta',
            timestamp: item.timestamp,
            data: { message_id: item.messageId ?? '', text: item.text },
          };
          next = applyWireToConversations(next, synthetic);
        }
        return next;
      });
    };

    const pump = (now: number) => {
      frame = null;
      if (pendingDeltas.size === 0) return;
      if (now - lastFlush < STREAM_FLUSH_MS) {
        frame = window.requestAnimationFrame(pump);
        return;
      }
      lastFlush = now;
      flushDeltas();
      if (pendingDeltas.size > 0) frame = window.requestAnimationFrame(pump);
    };

    const scheduleFlush = () => {
      if (frame === null) frame = window.requestAnimationFrame(pump);
    };

    const handleWireEvent = (event: WireEvent) => {
      const conversationId = event.conversation_id;
      if (reloadingRef.current.has(conversationId)) return;

      if (event.seq !== null) {
        const lastSeq = lastSeqRef.current.get(conversationId) ?? 0;
        if (event.seq <= lastSeq) return;
        lastSeqRef.current.set(conversationId, event.seq);
      }
      if (event.event_id) cursorsRef.current.set(conversationId, event.event_id);

      if (event.type === 'session.info') {
        const infoStatus = typeof event.data.status === 'string' ? event.data.status : '';
        const message = typeof event.data.message === 'string' ? event.data.message : '';
        if (infoStatus === 'history_expired') {
          for (const [key, item] of pendingDeltas) {
            if (item.conversationId === conversationId) pendingDeltas.delete(key);
          }
          setNotice('Conversation history changed; reloading from the local journal…');
          void reloadHistoryRef.current(conversationId);
        } else if (message) {
          setNotice(message);
        }
        return;
      }

      if (event.type === 'message.delta') {
        const messageId =
          typeof event.data.message_id === 'string' ? event.data.message_id : null;
        const text = typeof event.data.text === 'string' ? event.data.text : '';
        if (!text) return;
        const key = `${conversationId}:${event.turn_id ?? ''}:${messageId ?? ''}`;
        const generation = runtimeGenerationRef.current;
        const pending = pendingDeltas.get(key);
        if (pending && pending.generation === generation) {
          pending.text += text;
        } else {
          pendingDeltas.set(key, {
            conversationId,
            messageId,
            turnId: event.turn_id,
            text,
            timestamp: event.timestamp,
            generation,
          });
        }
        scheduleFlush();
        return;
      }

      // Preserve event order: any buffered text belongs before tool/status or
      // terminal events, which must also see the latest message content.
      flushDeltas();
      setConversations((previous) => applyWireToConversations(previous, event));

      const messageId =
        typeof event.data.message_id === 'string' ? event.data.message_id : null;
      if (
        event.type === 'message.done' ||
        event.type === 'message.error' ||
        event.type === 'turn.cancelled' ||
        event.type === 'turn.uncertain'
      ) {
        if (event.turn_id) {
          activeTurnsRef.current.delete(event.turn_id);
          if (turnByConversationRef.current.get(conversationId) === event.turn_id) {
            turnByConversationRef.current.delete(conversationId);
          }
        }
        pendingCancelRef.current.delete(conversationId);
        removeStopping(messageId);
      }
    };

    void backend
      .onEvent((adapterEvent) => {
        if (disposed) return;
        if (adapterEvent.type === 'stream') {
          const { conversationId, state, error } = adapterEvent;
          if (state === 'open') {
            reconnectAttemptsRef.current.delete(conversationId);
            setNotice((previous) =>
              previous && /(?:live conversation stream|stream closed|stream error)/i.test(previous)
                ? null
                : previous,
            );
            return;
          }
          if (
            activeConversationIdRef.current === conversationId &&
            canStreamRef.current
          ) {
            if (activeStreamRef.current === conversationId) {
              activeStreamRef.current = null;
            }
            if (state === 'error') {
              setNotice(
                error
                  ? `Live conversation stream error: ${error}. Reconnecting…`
                  : 'The live conversation stream was interrupted. Reconnecting…',
              );
            } else {
              setNotice('The live conversation stream closed. Reconnecting…');
            }
            scheduleReconnect(conversationId);
          }
          return;
        }
        handleWireEvent(adapterEvent.event);
      })
      .then((unlistenFn) => {
        if (disposed) unlistenFn();
        else unlisten = unlistenFn;
      })
      .catch((error) => {
        if (!disposed) {
          setNotice(`Couldn't subscribe to runtime events: ${toErrorMessage(error)}`);
        }
      });

    return () => {
      disposed = true;
      if (frame !== null) window.cancelAnimationFrame(frame);
      pendingDeltas.clear();
      unlisten?.();
    };
  }, [scheduleReconnect, removeStopping]);

  /* ----- Active conversation stream ------------------------------------- */
  useEffect(() => {
    const id = activeConversation?.id ?? null;
    const previous = activeConversationIdRef.current;
    if (previous === id) return;
    activeConversationIdRef.current = id;
    if (previous) {
      cancelReconnect(previous);
      if (activeStreamRef.current === previous) {
        activeStreamRef.current = null;
        void backend.closeStream(previous);
      }
    }
  }, [activeConversation?.id, cancelReconnect]);

  useEffect(() => {
    const id = activeConversation?.id ?? null;
    if (!id || !runtimeReady || status !== 'ready') {
      if (status !== 'ready' || !runtimeReady) {
        cancelAllReconnects();
        if (activeStreamRef.current) {
          const current = activeStreamRef.current;
          activeStreamRef.current = null;
          void backend.closeStream(current);
        }
      }
      return;
    }
    let cancelled = false;
    const open = async () => {
      const hydrated = await ensureHydrated(id);
      if (!hydrated || cancelled || activeConversationIdRef.current !== id) return;
      if (!canStreamRef.current) return;
      await openStreamFor(id);
    };
    void open();
    return () => {
      cancelled = true;
    };
  }, [
    activeConversation?.id,
    status,
    runtimeReady,
    ensureHydrated,
    openStreamFor,
    cancelAllReconnects,
  ]);

  /* ----- Sending / stopping --------------------------------------------- */
  const handleSend = useCallback(
    async (raw: string, attachments?: Attachment[]) => {
      const text = raw.trim();
      const files = attachments ?? [];
      if (!text && files.length === 0) return;

      const generation = runtimeGenerationRef.current;
      const inStudy = section === 'study';
      const agent: AgentId = inStudy ? 'parth' : activeAgent;
      const activeId = inStudy ? activeStudyConversationId : activeByAgentRef.current[agent];
      const live = conversationsRef.current;
      let conversation = activeId
        ? (live.find((item) => item.id === activeId) ?? null)
        : null;

      if (conversation && hydratingIds.has(conversation.id)) return;
      // Never allow two replies to overlap in the same conversation.
      if (conversation?.messages.some((message) => message.status === 'streaming')) return;

      setSendError(null);

      if (!conversation) {
        if (inStudy) {
          setSendError('Select or add a study unit first.');
          return;
        }
        if (draftsPendingRef.current.has(agent)) return;
        draftsPendingRef.current.add(agent);
        try {
          const created = await backend.createConversation('New conversation', agent);
          if (runtimeGenerationRef.current !== generation) return;
          const fresh: Conversation = { ...created, messages: [] };
          hydratedRef.current.add(fresh.id);
          cursorsRef.current.set(fresh.id, null);
          lastSeqRef.current.set(fresh.id, 0);
          setConversations((previous) => [fresh, ...previous]);
          setActiveByAgent((previous) => ({ ...previous, [agent]: fresh.id }));
          conversation = fresh;
        } catch (error) {
          if (runtimeGenerationRef.current === generation) {
            setSendError(toErrorMessage(error));
          }
          return;
        } finally {
          if (runtimeGenerationRef.current === generation) {
            draftsPendingRef.current.delete(agent);
          }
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
        attachments: files.map((attachment) => ({
          id: attachment.id,
          kind: attachment.kind,
          name: attachment.name,
        })),
        created_at: now,
      };
      const assistantMessage: Message = {
        id: assistantMessageId,
        role: 'assistant',
        content: '',
        status: 'streaming',
        attachments: [],
        created_at: now + 1,
        toolCalls: [],
        approvals: [],
        statusText: null,
      };

      autoReadCandidateRef.current = { conversationId, messageId: assistantMessageId };

      const titleSeed = text || files[0]?.name || 'Image';
      const previewText = text
        ? text.replace(/\s+/g, ' ').slice(0, 160)
        : `Image: ${files[0]?.name ?? 'attachment'}`;

      setConversations((previous) =>
        previous.map((item) =>
          item.id === conversationId
            ? {
                ...item,
                title:
                  item.title === 'New conversation' || !item.title.trim()
                    ? deriveTitle(titleSeed)
                    : item.title,
                updated_at: now,
                preview: previewText,
                message_count: item.messages.length + 2,
                messages: [...item.messages, userMessage, assistantMessage],
              }
            : item,
        ),
      );

      try {
        const accepted = await backend.sendMessage({
          conversationId,
          text,
          userMessageId,
          assistantMessageId,
          ...(files.length > 0 ? { attachments: files } : {}),
        });
        if (runtimeGenerationRef.current !== generation) return;
        activeTurnsRef.current.set(accepted.turn_id, {
          conversationId,
          messageId: accepted.assistant_message_id,
          agent,
        });
        turnByConversationRef.current.set(conversationId, accepted.turn_id);
        setConversations((previous) =>
          previous.map((item) =>
            item.id === conversationId
              ? {
                  ...item,
                  messages: item.messages.map((entry) =>
                    entry.id === accepted.assistant_message_id
                      ? { ...entry, turnId: accepted.turn_id }
                      : entry,
                  ),
                }
              : item,
          ),
        );

        if (pendingCancelRef.current.has(conversationId)) {
          pendingCancelRef.current.delete(conversationId);
          try {
            await backend.cancelTurn(accepted.turn_id);
          } catch (error) {
            if (runtimeGenerationRef.current === generation) {
              removeStopping(accepted.assistant_message_id);
              setSendError(`Couldn't stop this reply: ${toErrorMessage(error)}`);
            }
          }
        }
      } catch (error) {
        const message = toErrorMessage(error);
        if (runtimeGenerationRef.current === generation) {
          pendingCancelRef.current.delete(conversationId);
          removeStopping(assistantMessageId);
          setSendError(message);
        }
        // Even after a runtime swap, never leave the optimistic placeholder
        // spinning: mark it failed so the conversation cannot stay blocked.
        setConversations((previous) =>
          previous.map((item) =>
            item.id === conversationId
              ? {
                  ...item,
                  messages: item.messages.map((entry) =>
                    entry.id === assistantMessageId
                      ? {
                          ...entry,
                          error: `Couldn't send this message: ${message}`,
                          status: 'error' as const,
                          statusText: null,
                        }
                      : entry,
                  ),
                }
              : item,
          ),
        );
      }
    },
    [activeAgent, activeStudyConversationId, hydratingIds, removeStopping, section],
  );

  const handleStop = useCallback(async () => {
    const conversationId = activeConversationIdRef.current;
    if (!conversationId) return;
    const generation = runtimeGenerationRef.current;
    const conversation = conversationsRef.current.find((item) => item.id === conversationId);
    const streaming = conversation?.messages.find(
      (message) => message.role === 'assistant' && message.status === 'streaming',
    );
    const streamingId = streaming?.id ?? null;
    if (streamingId) {
      setStoppingIds((previous) => {
        const next = new Set(previous);
        next.add(streamingId);
        return next;
      });
    }
    const turnId = turnByConversationRef.current.get(conversationId);
    if (!turnId) {
      // The send request may still be in flight; cancel once it is accepted.
      pendingCancelRef.current.add(conversationId);
      return;
    }
    try {
      await backend.cancelTurn(turnId);
    } catch (error) {
      if (runtimeGenerationRef.current !== generation) return;
      pendingCancelRef.current.delete(conversationId);
      if (streamingId) removeStopping(streamingId);
      setSendError(`Couldn't stop this reply: ${toErrorMessage(error)}`);
    }
  }, [removeStopping]);

  const handleResolveApproval = useCallback(
    async (approvalId: string, decision: 'allow' | 'deny') => {
      const existing = findApproval(conversationsRef.current, approvalId);
      if (!existing || existing.submitting) return;
      const generation = runtimeGenerationRef.current;
      setApprovalState(approvalId, (approval) => {
        const { error: _error, ...rest } = approval;
        return { ...rest, submitting: true };
      });
      try {
        await backend.resolveApproval(approvalId, decision);
        if (runtimeGenerationRef.current !== generation) return;
        setApprovalState(approvalId, (approval) =>
          approval.status === 'pending' && approval.submitting
            ? { ...approval, submitting: false }
            : approval,
        );
      } catch (error) {
        if (runtimeGenerationRef.current !== generation) return;
        const message = toErrorMessage(error);
        setApprovalState(approvalId, (approval) =>
          // An SSE approval.resolved frame may have already finalized this card.
          approval.status === 'pending'
            ? { ...approval, submitting: false, error: message }
            : approval,
        );
      }
    },
    [setApprovalState],
  );

  /* ----- Stable view handlers (keep memoized message rows intact) -------- */
  const handleDismissSendError = useCallback(() => setSendError(null), []);
  const handleDismissNotice = useCallback(() => setNotice(null), []);
  const handleOpenSettings = useCallback(() => setSection('settings'), []);
  const handleStopAction = useCallback(() => {
    void handleStop();
  }, [handleStop]);
  const handleResolveApprovalAction = useCallback(
    (approvalId: string, decision: 'allow' | 'deny') => {
      void handleResolveApproval(approvalId, decision);
    },
    [handleResolveApproval],
  );
  const handleSpeakMessage = useCallback(
    (messageId: string, content: string) => {
      void voice.speakMessage(messageId, content);
    },
    [voice.speakMessage],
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

  const handleAttachFile = useCallback(
    (file: File) => uploadAttachmentFile(backend, file),
    [],
  );

  const handleRenameConversation = useCallback(
    async (id: string, title: string) => {
      const updated = await backend.renameConversation(id, title);
      setConversations((previous) =>
        previous.map((conversation) =>
          conversation.id === id
            ? {
                ...conversation,
                title: updated.title,
                updated_at: updated.updated_at,
              }
            : conversation,
        ),
      );
      setNotice('Conversation renamed.');
    },
    [],
  );

  const handleExportConversations = useCallback(async () => {
    const bundle = await backend.exportConversations();
    downloadConversationBundle(bundle);
    const count = bundle.conversations.length;
    setNotice(`Exported ${count} conversation${count === 1 ? '' : 's'}.`);
  }, []);

  const handleImportConversations = useCallback(
    async (bundle: ConversationExportBundle) => {
      const result = await backend.importConversations(bundle);
      if (result.imported > 0 && result.conversations.length > 0) {
        setConversations((previous) =>
          [...result.conversations, ...previous].sort(
            (a, b) => b.updated_at - a.updated_at,
          ),
        );
        setActiveByAgent((previous) => {
          const next = { ...previous };
          for (const agent of AGENT_ORDER) {
            const imported = result.conversations
              .filter((conversation) => conversation.agent === agent)
              .sort((a, b) => b.updated_at - a.updated_at)[0];
            if (imported) next[agent] = imported.id;
          }
          return next;
        });
        setSection('chat');
      }
      const count = result.imported;
      setNotice(`Imported ${count} conversation${count === 1 ? '' : 's'}.`);
    },
    [],
  );

  const handleDeleteConversation = useCallback(
    async (id: string) => {
      const target = conversationsRef.current.find((item) => item.id === id);
      if (!target) return;
      const generation = runtimeGenerationRef.current;
      cancelReconnect(id);
      if (activeStreamRef.current === id) {
        activeStreamRef.current = null;
        void backend.closeStream(id);
      }
      try {
        await backend.deleteConversation(id);
      } catch (error) {
        if (runtimeGenerationRef.current === generation) {
          setNotice(`Couldn't delete that conversation: ${toErrorMessage(error)}`);
        }
        return;
      }
      if (runtimeGenerationRef.current !== generation) return;
      hydratedRef.current.delete(id);
      cursorsRef.current.delete(id);
      lastSeqRef.current.delete(id);
      reloadingRef.current.delete(id);
      hydrationPromisesRef.current.delete(id);
      for (const [turnId, turn] of activeTurnsRef.current) {
        if (turn.conversationId === id) activeTurnsRef.current.delete(turnId);
      }
      if (turnByConversationRef.current.get(id)) {
        turnByConversationRef.current.delete(id);
      }
      pendingCancelRef.current.delete(id);
      const remaining = conversationsRef.current
        .filter((item) => item.id !== id && item.agent === target.agent && !item.study)
        .sort((a, b) => b.updated_at - a.updated_at);
      setConversations((previous) => previous.filter((item) => item.id !== id));
      setActiveByAgent((previous) =>
        previous[target.agent] === id
          ? { ...previous, [target.agent]: remaining[0]?.id ?? null }
          : previous,
      );
      setNotice('Conversation deleted.');
    },
    [cancelReconnect],
  );

  const toggleStudy = useCallback(() => {
    setSection((previous) => (previous === 'study' ? 'chat' : 'study'));
    setSendError(null);
  }, []);

  const toggleSettings = useCallback(() => {
    setSection((previous) => (previous === 'settings' ? 'chat' : 'settings'));
  }, []);

  const handleStudySelectUnit = useCallback((unit: { conversation_id: string }) => {
    setActiveStudyConversationId(unit.conversation_id);
    setSendError(null);
  }, []);

  const handleStudyConversationCreated = useCallback((conversation: Conversation) => {
    const fresh: Conversation = { ...conversation, messages: conversation.messages ?? [] };
    hydratedRef.current.add(fresh.id);
    cursorsRef.current.set(fresh.id, null);
    lastSeqRef.current.set(fresh.id, 0);
    setConversations((previous) =>
      previous.some((item) => item.id === fresh.id) ? previous : [fresh, ...previous],
    );
    setActiveStudyConversationId(fresh.id);
    setSendError(null);
  }, []);

  const handleStudyConversationsRemoved = useCallback(
    (ids: string[]) => {
      if (ids.length === 0) return;
      const removed = new Set(ids);
      for (const id of ids) {
        cancelReconnect(id);
        if (activeStreamRef.current === id) {
          activeStreamRef.current = null;
          void backend.closeStream(id);
        }
        hydratedRef.current.delete(id);
        cursorsRef.current.delete(id);
        lastSeqRef.current.delete(id);
        reloadingRef.current.delete(id);
        hydrationPromisesRef.current.delete(id);
        for (const [turnId, turn] of activeTurnsRef.current) {
          if (turn.conversationId === id) activeTurnsRef.current.delete(turnId);
        }
        if (turnByConversationRef.current.get(id)) {
          turnByConversationRef.current.delete(id);
        }
        pendingCancelRef.current.delete(id);
      }
      setConversations((previous) => previous.filter((item) => !removed.has(item.id)));
      setActiveStudyConversationId((previous) =>
        previous && removed.has(previous) ? null : previous,
      );
    },
    [cancelReconnect],
  );

  const handleRetryConnection = useCallback(() => {
    if (runtime.supported && !runtimeReady) {
      void runtime.restart();
      return;
    }
    void loadConversations();
  }, [loadConversations, runtime, runtimeReady]);

  /* ----- Keyboard shortcuts --------------------------------------------- */
  useEffect(() => {
    const handleKeyDown = (event: globalThis.KeyboardEvent) => {
      const mod = event.ctrlKey || event.metaKey;
      const key = event.key.toLowerCase();
      const zoomAction = zoomActionForKey(event);

      if (zoomAction) {
        event.preventDefault();
        setZoom((previous) => nextZoom(previous, zoomAction));
        return;
      }
      if (mod && key === 'b') {
        event.preventDefault();
        toggleSidebar();
        return;
      }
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
      if (event.key === 'Escape' && (section === 'settings' || section === 'study')) {
        setSection('chat');
      }
    };

    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [handleNewChat, handleSelectAgent, section, toggleSettings, toggleSidebar]);

  const isMock = backend.isMock;
  const hydratingActive = Boolean(
    activeConversation && hydratingIds.has(activeConversation.id),
  );

  const chatView = (agent: AgentId) => (
    <ChatView
      agent={agent}
      conversation={activeConversation}
      status={status}
      connectionError={connectionError}
      sendError={sendError}
      notice={notice}
      hydrating={hydratingActive}
      isMock={isMock}
      health={runtimeHealth.health}
      stoppingMessageIds={stoppingIds}
      onDismissSendError={handleDismissSendError}
      onDismissNotice={handleDismissNotice}
      onSend={handleSend}
      onAttachFile={handleAttachFile}
      onStop={handleStopAction}
      onResolveApproval={handleResolveApprovalAction}
      onRetryConnection={handleRetryConnection}
      onOpenSettings={handleOpenSettings}
      voiceStatus={voice.status}
      voiceSpeech={voice.speech}
      speechError={voice.speechError}
      speechNotice={voice.speechNotice}
      onTranscribe={voice.transcribe}
      onSpeak={handleSpeakMessage}
      onStopSpeaking={voice.stopSpeaking}
      onDismissSpeechError={voice.clearSpeechError}
      onDismissSpeechNotice={voice.clearSpeechNotice}
    />
  );

  return (
    <div className="flex h-screen w-screen overflow-hidden bg-bg font-sans text-ink antialiased">
      <NavRail
        activeAgent={activeAgent}
        onSelectAgent={handleSelectAgent}
        section={section}
        onToggleStudy={toggleStudy}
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
            isMock={isMock}
            health={runtimeHealth.health}
            collapsed={sidebarCollapsed}
            onToggleCollapse={toggleSidebar}
            onSelect={handleSelectConversation}
            onNew={handleNewChat}
            onDelete={handleDeleteConversation}
            onRename={handleRenameConversation}
            onExport={handleExportConversations}
            onImport={handleImportConversations}
            onOpenSettings={handleOpenSettings}
          />
          {chatView(activeAgent)}
        </>
      ) : section === 'study' ? (
        <StudyView
          study={study}
          isMock={isMock}
          selectedConversationId={activeStudyConversationId}
          onSelectUnit={handleStudySelectUnit}
          onConversationCreated={handleStudyConversationCreated}
          onConversationsRemoved={handleStudyConversationsRemoved}
        >
          {activeConversation ? chatView('parth') : null}
        </StudyView>
      ) : (
        <SettingsView
          theme={theme}
          onThemeChange={setTheme}
          activeAgent={activeAgent}
          onSelectAgent={setActiveAgent}
          connectionStatus={status}
          connectionError={connectionError}
          onRetryConnection={handleRetryConnection}
          onBack={() => setSection('chat')}
          transportLabel={backend.transportLabel}
          isMock={isMock}
          health={runtimeHealth.health}
          healthError={runtimeHealth.error}
          runtime={runtime.status}
          runtimeError={runtime.error}
          runtimeRestarting={runtime.restarting}
          runtimeSupported={runtime.supported}
          onRestartRuntime={() => void runtime.restart()}
          voice={voice.status}
          voiceError={voice.error}
          voiceLoading={voice.loading}
          autoRead={voice.autoRead}
          onToggleAutoRead={voice.setAutoRead}
          onInstallVoice={(component) => void voice.installModels(component)}
          onRefreshVoice={() => void voice.refresh()}
          modelSettings={modelSettings}
        />
      )}
    </div>
  );
}
