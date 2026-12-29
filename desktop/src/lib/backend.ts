import { invoke } from '@tauri-apps/api/core';
import { listen } from '@tauri-apps/api/event';
import type { AgentId } from './agents';

export type MessageRole = 'user' | 'assistant' | 'system';
export type MessageStatus = 'done' | 'streaming' | 'error' | 'stopped';
export type ConnectionStatus = 'loading' | 'ready' | 'error';

export interface Attachment {
  id: string;
  kind: string;
  name: string;
}

export interface AttachmentUploadResult {
  ok: boolean;
  attachment: Attachment;
  url: string;
}

export interface StudyUnit {
  id: string;
  title: string;
  file: string;
  conversation_id: string;
  created_at: number;
  updated_at: number;
  file_exists?: boolean;
}

export interface StudySubject {
  id: string;
  name: string;
  folder: string;
  folder_exists?: boolean;
  created_at: number;
  updated_at: number;
  units: StudyUnit[];
}

export interface StudyState {
  ok: boolean;
  subjects: StudySubject[];
}

export type StudyAction = 'add_subject' | 'delete_subject' | 'add_unit' | 'delete_unit';

export interface StudyConversationLink {
  subject_id: string;
  unit_id: string;
}

export interface StudyActionResult {
  ok: boolean;
  message: string;
  state?: StudyState;
  conversation?: Conversation;
  removed_conversation_ids?: string[];
}

export interface ModelInfo {
  name: string;
  size: number;
  params: string;
  family: string;
}

export interface ModelsState {
  ok: boolean;
  models: ModelInfo[];
  current: string | null;
}

export interface RuntimeSettings {
  ok: boolean;
  tools: boolean;
  think: boolean;
  model: string | null;
}

export interface ModelSetResult {
  ok: boolean;
  model: string;
  current: string;
}

export interface ModelUnloadResult {
  ok: boolean;
  pending: boolean;
  message: string;
}

/** Token/context accounting reported for one assistant turn. */
export interface MessageUsage {
  prompt_tokens: number;
  completion_tokens: number;
  context_limit: number;
  remaining_tokens: number;
  percent: number;
  estimated: boolean;
  model?: string;
  /** Additive agent telemetry when Ollama reports timings. */
  eval_duration_ms?: number;
  prompt_eval_duration_ms?: number;
  tokens_per_second?: number;
  /** Per-turn scalar telemetry (P4-6); never carries tool args or file text. */
  duration_ms?: number;
  model_calls?: number;
  tool_rounds?: number;
  tool_calls?: number;
  cache_hits?: number;
}

export interface ToolActivity {
  call_id: string;
  name: string;
  args: Record<string, unknown>;
  status: 'running' | 'done' | 'error' | 'cancelled' | string;
  summary?: string | null;
}

export type ApprovalStatus = 'pending' | 'allow' | 'deny' | 'cancelled' | 'expired';

export interface ApprovalCard {
  approval_id: string;
  call_id: string | null;
  command: string;
  risk: string;
  expires_at: string | null;
  /** UI guard while the decision request is in flight. */
  submitting?: boolean;
  /** Honest failure detail if the decision could not be delivered. */
  error?: string;
  status: ApprovalStatus;
}

export interface Message {
  id: string;
  role: MessageRole;
  content: string;
  status: MessageStatus;
  attachments: Attachment[];
  created_at: number;
  /** Runtime turn that produced this assistant message (when known). */
  turnId?: string;
  toolCalls?: ToolActivity[];
  approvals?: ApprovalCard[];
  statusText?: string | null;
  /** Failure detail for an assistant message with `status: 'error'`. */
  error?: string;
  /** Token/context usage reported when this assistant reply completed. */
  usage?: MessageUsage;
}

export interface Conversation {
  id: string;
  title: string;
  agent: AgentId;
  messages: Message[];
  created_at: number;
  updated_at: number;
  /** Last-message preview supplied by the runtime metadata list. */
  preview?: string;
  message_count?: number;
  /** Study workspace link (absent on normal chats). */
  study?: StudyConversationLink;
}

/** Portable display-history bundle used by export/import (additive). */
export interface ConversationExportBundle {
  version: number;
  exported_at?: number;
  conversations: Conversation[];
}

export interface ConversationImportResult {
  ok: boolean;
  imported: number;
  conversations: Conversation[];
}

/** One decoded frame from the runtime SSE stream (frozen v1 wire event). */
export interface WireEvent {
  event_id: string | null;
  seq: number | null;
  conversation_id: string;
  turn_id: string | null;
  type: string;
  timestamp: string;
  data: Record<string, unknown>;
}

export type AdapterEvent =
  | { type: 'wire'; event: WireEvent }
  | {
      type: 'stream';
      conversationId: string;
      state: 'open' | 'closed' | 'error';
      error: string | null;
    };

export interface SendMessageInput {
  conversationId: string;
  text: string;
  userMessageId: string;
  assistantMessageId: string;
  attachments?: Attachment[];
}

export interface AcceptedTurn {
  accepted: true;
  conversation_id: string;
  turn_id: string;
  agent: AgentId;
  user_message_id: string;
  assistant_message_id: string;
  stream_url: string;
}

export interface MessagePage {
  conversation_id: string;
  messages: Message[];
  last_event_id: string | null;
}

export interface AgentHealth {
  available: boolean;
  reason: string;
  model?: string;
  detail?: string;
}

export interface RuntimeHealth {
  status: string;
  version: string;
  protocol_version: number;
  phase: number;
  mock: boolean;
  turns_available: boolean;
  agents: Record<AgentId, AgentHealth>;
  warnings?: string[];
}

export type VoiceComponent = 'stt' | 'tts' | 'all';

export interface VoiceEngineStatus {
  name: string;
  available: boolean;
  reason: string;
  version?: string;
  detail?: string;
}

export interface VoiceComponentStatus {
  available: boolean;
  installed: boolean;
  reason: string;
  model: string;
  label?: string;
  download_bytes?: number;
  missing?: string[];
}

export interface VoiceInstallStatus {
  active: boolean;
  component: VoiceComponent | null;
  phase: string;
  downloaded: number;
  total: number;
  percent: number;
  current: string | null;
  error: string | null;
  started_at?: number | null;
  finished_at?: number | null;
}

export interface VoiceStatus {
  tier: string;
  engine: VoiceEngineStatus;
  stt: VoiceComponentStatus;
  tts: VoiceComponentStatus;
  install: VoiceInstallStatus;
  limits: {
    max_audio_seconds: number;
    max_text_chars: number;
    sample_rate: number;
  };
  voice_dir?: string;
}

export interface VoiceTranscription {
  text: string;
  model?: string;
  label?: string;
  duration_seconds?: number;
  elapsed_ms?: number;
}

export interface VoiceSpeech {
  blob: Blob;
  mime: string;
  bytes: number;
}

export class BackendError extends Error {
  readonly code: string;

  constructor(message: string, code = 'backend_error') {
    super(message);
    this.name = 'BackendError';
    this.code = code;
  }
}

export function toBackendError(cause: unknown, fallbackCode = 'backend_error'): BackendError {
  if (cause instanceof BackendError) return cause;
  if (typeof cause === 'string') {
    const trimmed = cause.trim();
    if (trimmed.startsWith('{')) {
      try {
        const parsed = JSON.parse(trimmed) as { code?: unknown; message?: unknown };
        if (parsed && typeof parsed === 'object') {
          const message = typeof parsed.message === 'string' ? parsed.message : trimmed;
          const code = typeof parsed.code === 'string' ? parsed.code : fallbackCode;
          return new BackendError(message, code);
        }
      } catch {
        // Fall through to the plain string message.
      }
    }
    return new BackendError(trimmed || 'Unknown error', fallbackCode);
  }
  if (cause && typeof cause === 'object') {
    const record = cause as { message?: unknown; code?: unknown };
    if (typeof record.message === 'string') {
      const code = typeof record.code === 'string' ? record.code : fallbackCode;
      return new BackendError(record.message, code);
    }
  }
  if (cause instanceof Error) return new BackendError(cause.message, fallbackCode);
  return new BackendError('Unknown error', fallbackCode);
}

/**
 * The replaceable boundary between the desktop UI and the reasoning runtime.
 *
 *  - `tauri`: the real local runtime sidecar over the token-safe Rust bridge
 *    (`runtime_bridge.rs` -> loopback HTTP/SSE, frozen v1 protocol).
 *  - `browser`: an in-page preview mock used only when the UI is opened in a
 *    plain browser. It is labeled as mock everywhere and never pretends to be
 *    the real agents.
 */
export interface BackendAdapter {
  readonly kind: 'tauri' | 'browser';
  readonly isMock: boolean;
  readonly transportLabel: string;
  listConversations(): Promise<Conversation[]>;
  listMessages(conversationId: string): Promise<MessagePage>;
  createConversation(title: string, agent: AgentId): Promise<Conversation>;
  renameConversation(conversationId: string, title: string): Promise<Conversation>;
  exportConversations(): Promise<ConversationExportBundle>;
  importConversations(bundle: ConversationExportBundle): Promise<ConversationImportResult>;
  deleteConversation(conversationId: string): Promise<void>;
  sendMessage(input: SendMessageInput): Promise<AcceptedTurn>;
  uploadAttachment(name: string, base64: string): Promise<AttachmentUploadResult>;
  getAttachment(attachmentId: string): Promise<{ blob: Blob; mime: string; bytes: number }>;
  studyState(): Promise<StudyState>;
  studyAction(action: StudyAction, payload?: Record<string, unknown>): Promise<StudyActionResult>;
  listModels(): Promise<ModelsState>;
  setModel(model: string): Promise<ModelSetResult>;
  unloadModel(): Promise<ModelUnloadResult>;
  getSettings(): Promise<RuntimeSettings>;
  updateSettings(update: { tools?: boolean; think?: boolean }): Promise<RuntimeSettings>;
  cancelTurn(turnId: string): Promise<void>;
  resolveApproval(approvalId: string, decision: 'allow' | 'deny'): Promise<void>;
  openStream(conversationId: string, afterEventId: string | null): Promise<void>;
  closeStream(conversationId: string): Promise<void>;
  health(): Promise<RuntimeHealth>;
  voiceStatus(): Promise<VoiceStatus>;
  voiceTranscribe(pcm: ArrayBuffer): Promise<VoiceTranscription>;
  voiceSpeak(text: string): Promise<VoiceSpeech>;
  voiceInstall(component: VoiceComponent): Promise<VoiceStatus>;
  onEvent(handler: (event: AdapterEvent) => void): Promise<() => void>;
}

function isTauriRuntime(): boolean {
  return (
    typeof window !== 'undefined' &&
    ('__TAURI_INTERNALS__' in window || '__TAURI__' in window)
  );
}

// ---------------------------------------------------------------------------
// Normalization helpers
// ---------------------------------------------------------------------------

function normalizeAgent(value: unknown): AgentId {
  return value === 'nala' ? 'nala' : 'parth';
}

function normalizeToolCall(raw: unknown): ToolActivity | null {
  const record = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>;
  const callId = typeof record.call_id === 'string' ? record.call_id : '';
  if (!callId) return null;
  const args =
    record.args && typeof record.args === 'object' && !Array.isArray(record.args)
      ? (record.args as Record<string, unknown>)
      : {};
  return {
    call_id: callId,
    name: typeof record.name === 'string' ? record.name : '',
    args,
    status:
      typeof record.status === 'string' && record.status ? record.status : 'running',
    summary: typeof record.summary === 'string' ? record.summary : null,
  };
}

function normalizeApproval(raw: unknown): ApprovalCard | null {
  const record = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>;
  const approvalId = typeof record.approval_id === 'string' ? record.approval_id : '';
  if (!approvalId) return null;
  const rawStatus = record.status;
  const status: ApprovalStatus =
    rawStatus === 'pending' ||
    rawStatus === 'allow' ||
    rawStatus === 'deny' ||
    rawStatus === 'cancelled' ||
    rawStatus === 'expired'
      ? rawStatus
      : rawStatus === 'canceled'
        ? 'cancelled'
        : 'pending';
  const approval: ApprovalCard = {
    approval_id: approvalId,
    call_id: typeof record.call_id === 'string' ? record.call_id : null,
    command: typeof record.command === 'string' ? record.command : '',
    risk: typeof record.risk === 'string' && record.risk ? record.risk : 'medium',
    expires_at: typeof record.expires_at === 'string' ? record.expires_at : null,
    status,
  };
  if (record.submitting === true) approval.submitting = true;
  if (typeof record.error === 'string' && record.error) approval.error = record.error;
  return approval;
}

export function normalizeUsage(raw: unknown): MessageUsage | null {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const record = raw as Record<string, unknown>;
  const numeric = (value: unknown, fallback: number): number =>
    typeof value === 'number' && Number.isFinite(value) ? value : fallback;
  const contextLimit = numeric(record.context_limit ?? record.contextLimit, 0);
  if (contextLimit <= 0) return null;
  const promptTokens = Math.max(
    0,
    numeric(record.prompt_tokens ?? record.promptTokens, 0),
  );
  const completionTokens = Math.max(
    0,
    numeric(record.completion_tokens ?? record.completionTokens, 0),
  );
  const remainingTokens = Math.max(
    0,
    numeric(
      record.remaining_tokens ?? record.remainingTokens,
      Math.max(0, contextLimit - promptTokens),
    ),
  );
  const percentRaw = numeric(
    record.percent,
    Math.min(100, (promptTokens / contextLimit) * 100),
  );
  const usage: MessageUsage = {
    prompt_tokens: promptTokens,
    completion_tokens: completionTokens,
    context_limit: contextLimit,
    remaining_tokens: remainingTokens,
    percent: Math.max(0, Math.min(100, percentRaw)),
    estimated: record.estimated === true,
  };
  if (typeof record.model === 'string' && record.model.trim()) {
    usage.model = record.model;
  }
  const nonNegative = (value: unknown): number | undefined =>
    typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : undefined;
  const evalMs = nonNegative(record.eval_duration_ms);
  if (evalMs !== undefined) usage.eval_duration_ms = evalMs;
  const promptMs = nonNegative(record.prompt_eval_duration_ms);
  if (promptMs !== undefined) usage.prompt_eval_duration_ms = promptMs;
  const tps = nonNegative(record.tokens_per_second);
  if (tps !== undefined) usage.tokens_per_second = tps;
  const durationMs = nonNegative(record.duration_ms);
  if (durationMs !== undefined) usage.duration_ms = durationMs;
  const nonNegativeInt = (value: unknown): number | undefined =>
    typeof value === 'number' &&
    Number.isFinite(value) &&
    Number.isInteger(value) &&
    value >= 0
      ? value
      : undefined;
  const modelCalls = nonNegativeInt(record.model_calls);
  if (modelCalls !== undefined) usage.model_calls = modelCalls;
  const toolRounds = nonNegativeInt(record.tool_rounds);
  if (toolRounds !== undefined) usage.tool_rounds = toolRounds;
  const toolCalls = nonNegativeInt(record.tool_calls);
  if (toolCalls !== undefined) usage.tool_calls = toolCalls;
  const cacheHits = nonNegativeInt(record.cache_hits);
  if (cacheHits !== undefined) usage.cache_hits = cacheHits;
  return usage;
}

export function normalizeMessage(raw: unknown): Message {
  const record = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>;
  let status: MessageStatus =
    record.status === 'streaming' || record.status === 'error' || record.status === 'stopped'
      ? record.status
      : 'done';
  let content = typeof record.content === 'string' ? record.content : '';
  let statusText =
    typeof record.status_text === 'string'
      ? record.status_text
      : typeof record.statusText === 'string'
        ? record.statusText
        : null;
  // Older stores recorded a cancel as an error with this fixed text; present it
  // as the neutral "stopped" state instead of a red failure.
  if (status === 'error' && content.trim() === 'Stopped by user.') {
    status = 'stopped';
    content = '';
    statusText = statusText ?? 'Stopped by user.';
  }
  // Newer stores keep the partial reply in `content` and the failure detail in
  // `error`. Legacy records have no `error` key and put the detail in `content`.
  let messageError =
    typeof record.error === 'string' && record.error.trim()
      ? record.error.trim()
      : typeof record.error_text === 'string' && record.error_text.trim()
        ? record.error_text.trim()
        : null;
  if (status === 'error' && !messageError && !('error' in record) && content.trim()) {
    messageError = content.trim();
    content = '';
  }
  const rawToolCalls = Array.isArray(record.tool_calls)
    ? record.tool_calls
    : Array.isArray(record.toolCalls)
      ? record.toolCalls
      : [];
  const rawApprovals = Array.isArray(record.approvals) ? record.approvals : [];
  const turnId =
    typeof record.turn_id === 'string'
      ? record.turn_id
      : typeof record.turnId === 'string'
        ? record.turnId
        : undefined;
  const message: Message = {
    id: String(record.id ?? ''),
    role:
      record.role === 'user' ? 'user' : record.role === 'system' ? 'system' : 'assistant',
    content,
    status,
    attachments: Array.isArray(record.attachments)
      ? (record.attachments as unknown[])
          .map(normalizeAttachment)
          .filter((attachment): attachment is Attachment => attachment !== null)
      : [],
    created_at:
      typeof record.created_at === 'number'
        ? record.created_at
        : Math.floor(Date.now() / 1000),
    toolCalls: rawToolCalls
      .map(normalizeToolCall)
      .filter((call): call is ToolActivity => call !== null),
    approvals: rawApprovals
      .map(normalizeApproval)
      .filter((approval): approval is ApprovalCard => approval !== null),
    statusText,
  };
  if (turnId) message.turnId = turnId;
  if (status === 'error' && messageError) message.error = messageError;
  const usage = normalizeUsage(record.usage);
  if (usage) message.usage = usage;
  return message;
}

function normalizeAttachment(raw: unknown): Attachment | null {
  if (!raw || typeof raw !== 'object') return null;
  const record = raw as Record<string, unknown>;
  const id = typeof record.id === 'string' ? record.id.trim() : '';
  if (!id) return null;
  return {
    id,
    kind: typeof record.kind === 'string' && record.kind ? record.kind : 'image',
    name: typeof record.name === 'string' && record.name ? record.name : id,
  };
}

function normalizeConversation(raw: unknown): Conversation {
  const record = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>;
  const messages = Array.isArray(record.messages)
    ? record.messages.map(normalizeMessage)
    : [];
  const conversation: Conversation = {
    id: String(record.id ?? ''),
    title:
      typeof record.title === 'string' && record.title.trim()
        ? record.title
        : 'New conversation',
    agent: normalizeAgent(record.agent),
    messages,
    created_at: typeof record.created_at === 'number' ? record.created_at : 0,
    updated_at: typeof record.updated_at === 'number' ? record.updated_at : 0,
  };
  if (typeof record.preview === 'string') conversation.preview = record.preview;
  if (typeof record.message_count === 'number') {
    conversation.message_count = record.message_count;
  }
  if (record.study && typeof record.study === 'object') {
    const study = record.study as Record<string, unknown>;
    const subjectId = typeof study.subject_id === 'string' ? study.subject_id.trim() : '';
    const unitId = typeof study.unit_id === 'string' ? study.unit_id.trim() : '';
    if (subjectId && unitId) {
      conversation.study = { subject_id: subjectId, unit_id: unitId };
    }
  }
  return conversation;
}

export function normalizeAttachmentUpload(raw: unknown): AttachmentUploadResult {
  const record = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>;
  const attachment = normalizeAttachment(record.attachment);
  if (!attachment) {
    throw new BackendError('The runtime did not return the uploaded attachment.', 'invalid_response');
  }
  const url =
    typeof record.url === 'string' && record.url
      ? record.url
      : `/v1/attachments/${encodeURIComponent(attachment.id)}`;
  return { ok: record.ok !== false, attachment, url };
}

export function normalizeStudyState(raw: unknown): StudyState {
  const record = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>;
  const subjects: StudySubject[] = [];
  for (const item of Array.isArray(record.subjects) ? record.subjects : []) {
    if (!item || typeof item !== 'object') continue;
    const row = item as Record<string, unknown>;
    const id = typeof row.id === 'string' ? row.id.trim() : '';
    const name = typeof row.name === 'string' ? row.name.trim() : '';
    const folder = typeof row.folder === 'string' ? row.folder : '';
    if (!id || !name || !folder) continue;
    const units: StudyUnit[] = [];
    for (const rawUnit of Array.isArray(row.units) ? row.units : []) {
      if (!rawUnit || typeof rawUnit !== 'object') continue;
      const unitRow = rawUnit as Record<string, unknown>;
      const unitId = typeof unitRow.id === 'string' ? unitRow.id.trim() : '';
      const conversationId =
        typeof unitRow.conversation_id === 'string' ? unitRow.conversation_id.trim() : '';
      if (!unitId || !conversationId) continue;
      const unit: StudyUnit = {
        id: unitId,
        title:
          typeof unitRow.title === 'string' && unitRow.title.trim()
            ? unitRow.title
            : 'Unit',
        file: typeof unitRow.file === 'string' ? unitRow.file : '',
        conversation_id: conversationId,
        created_at:
          typeof unitRow.created_at === 'number' && Number.isFinite(unitRow.created_at)
            ? unitRow.created_at
            : 0,
        updated_at:
          typeof unitRow.updated_at === 'number' && Number.isFinite(unitRow.updated_at)
            ? unitRow.updated_at
            : 0,
      };
      if (typeof unitRow.file_exists === 'boolean') unit.file_exists = unitRow.file_exists;
      units.push(unit);
    }
    const subject: StudySubject = {
      id,
      name,
      folder,
      created_at:
        typeof row.created_at === 'number' && Number.isFinite(row.created_at)
          ? row.created_at
          : 0,
      updated_at:
        typeof row.updated_at === 'number' && Number.isFinite(row.updated_at)
          ? row.updated_at
          : 0,
      units,
    };
    if (typeof row.folder_exists === 'boolean') subject.folder_exists = row.folder_exists;
    subjects.push(subject);
  }
  return { ok: record.ok !== false, subjects };
}

export function normalizeStudyActionResult(raw: unknown): StudyActionResult {
  const record = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>;
  const result: StudyActionResult = {
    ok: record.ok !== false,
    message: typeof record.message === 'string' ? record.message : '',
  };
  if ('state' in record) result.state = normalizeStudyState(record.state);
  if (record.conversation && typeof record.conversation === 'object') {
    result.conversation = normalizeConversation(record.conversation);
  }
  if (Array.isArray(record.removed_conversation_ids)) {
    result.removed_conversation_ids = record.removed_conversation_ids.filter(
      (value): value is string => typeof value === 'string' && value.length > 0,
    );
  }
  return result;
}

export function normalizeModelsState(raw: unknown): ModelsState {
  const record = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>;
  const models: ModelInfo[] = [];
  for (const item of Array.isArray(record.models) ? record.models : []) {
    if (!item || typeof item !== 'object') continue;
    const row = item as Record<string, unknown>;
    const name = typeof row.name === 'string' ? row.name.trim() : '';
    if (!name) continue;
    models.push({
      name,
      size: typeof row.size === 'number' && Number.isFinite(row.size) ? row.size : 0,
      params: typeof row.params === 'string' ? row.params : '',
      family: typeof row.family === 'string' ? row.family : '',
    });
  }
  const current =
    typeof record.current === 'string' && record.current.trim() ? record.current.trim() : null;
  return { ok: record.ok !== false, models, current };
}

export function normalizeRuntimeSettings(raw: unknown): RuntimeSettings {
  const record = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>;
  return {
    ok: record.ok !== false,
    tools: record.tools !== false,
    think: record.think === true,
    model: typeof record.model === 'string' && record.model.trim() ? record.model.trim() : null,
  };
}

export function normalizeModelUnload(raw: unknown): ModelUnloadResult {
  const record = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>;
  return {
    ok: record.ok !== false,
    pending: record.pending === true,
    message: typeof record.message === 'string' ? record.message : '',
  };
}

function normalizeHealth(raw: unknown): RuntimeHealth {
  const record = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>;
  const agentsRaw = (record.agents && typeof record.agents === 'object'
    ? record.agents
    : {}) as Record<string, unknown>;
  const agent = (id: AgentId): AgentHealth => {
    const info = (agentsRaw[id] && typeof agentsRaw[id] === 'object'
      ? agentsRaw[id]
      : {}) as Record<string, unknown>;
    return {
      available: info.available === true,
      reason: typeof info.reason === 'string' ? info.reason : 'unknown',
      ...(typeof info.model === 'string' ? { model: info.model } : {}),
      ...(typeof info.detail === 'string' ? { detail: info.detail } : {}),
    };
  };
  return {
    status: typeof record.status === 'string' ? record.status : 'unknown',
    version: typeof record.version === 'string' ? record.version : 'unknown',
    protocol_version:
      typeof record.protocol_version === 'number' ? record.protocol_version : 0,
    phase: typeof record.phase === 'number' ? record.phase : 0,
    mock: record.mock === true,
    turns_available: record.turns_available === true,
    agents: { parth: agent('parth'), nala: agent('nala') },
    warnings: Array.isArray(record.warnings)
      ? record.warnings.filter((item): item is string => typeof item === 'string')
      : [],
  };
}

export function normalizeVoiceStatus(raw: unknown): VoiceStatus {
  const record = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>;
  const engineRaw = (record.engine && typeof record.engine === 'object'
    ? record.engine
    : {}) as Record<string, unknown>;
  const installRaw = (record.install && typeof record.install === 'object'
    ? record.install
    : {}) as Record<string, unknown>;
  const limitsRaw = (record.limits && typeof record.limits === 'object'
    ? record.limits
    : {}) as Record<string, unknown>;

  const component = (value: unknown): VoiceComponentStatus => {
    const info = (value && typeof value === 'object' ? value : {}) as Record<string, unknown>;
    const missing = Array.isArray(info.missing)
      ? info.missing.filter((entry): entry is string => typeof entry === 'string')
      : [];
    const status: VoiceComponentStatus = {
      available: info.available === true,
      installed: info.installed === true,
      reason: typeof info.reason === 'string' ? info.reason : 'unknown',
      model: typeof info.model === 'string' ? info.model : '',
    };
    if (typeof info.label === 'string') status.label = info.label;
    if (typeof info.download_bytes === 'number' && Number.isFinite(info.download_bytes)) {
      status.download_bytes = info.download_bytes;
    }
    if (missing.length > 0) status.missing = missing;
    return status;
  };

  const downloaded = Math.max(
    0,
    typeof installRaw.downloaded === 'number' && Number.isFinite(installRaw.downloaded)
      ? installRaw.downloaded
      : 0,
  );
  const total = Math.max(
    0,
    typeof installRaw.total === 'number' && Number.isFinite(installRaw.total)
      ? installRaw.total
      : 0,
  );
  const rawPercent =
    typeof installRaw.percent === 'number' && Number.isFinite(installRaw.percent)
      ? installRaw.percent
      : total > 0
        ? (downloaded / total) * 100
        : 0;
  const rawComponent = installRaw.component;
  const install: VoiceInstallStatus = {
    active: installRaw.active === true,
    component:
      rawComponent === 'stt' || rawComponent === 'tts' || rawComponent === 'all'
        ? rawComponent
        : null,
    phase: typeof installRaw.phase === 'string' ? installRaw.phase : 'idle',
    downloaded,
    total,
    percent: Math.max(0, Math.min(100, rawPercent)),
    current: typeof installRaw.current === 'string' ? installRaw.current : null,
    error: typeof installRaw.error === 'string' ? installRaw.error : null,
  };

  const engine: VoiceEngineStatus = {
    name: typeof engineRaw.name === 'string' ? engineRaw.name : 'sherpa-onnx',
    available: engineRaw.available === true,
    reason: typeof engineRaw.reason === 'string' ? engineRaw.reason : 'unknown',
  };
  if (typeof engineRaw.version === 'string') engine.version = engineRaw.version;
  if (typeof engineRaw.detail === 'string') engine.detail = engineRaw.detail;

  const status: VoiceStatus = {
    tier: typeof record.tier === 'string' ? record.tier : 'lightweight',
    engine,
    stt: component(record.stt),
    tts: component(record.tts),
    install,
    limits: {
      max_audio_seconds:
        typeof limitsRaw.max_audio_seconds === 'number'
          ? limitsRaw.max_audio_seconds
          : 60,
      max_text_chars:
        typeof limitsRaw.max_text_chars === 'number' ? limitsRaw.max_text_chars : 4000,
      sample_rate:
        typeof limitsRaw.sample_rate === 'number' ? limitsRaw.sample_rate : 16000,
    },
  };
  if (typeof record.voice_dir === 'string' && record.voice_dir) {
    status.voice_dir = record.voice_dir;
  }
  return status;
}

function normalizeWireEvent(raw: unknown, fallbackConversationId: string): WireEvent | null {
  if (!raw || typeof raw !== 'object') return null;
  const record = raw as Record<string, unknown>;
  const data =
    record.data && typeof record.data === 'object'
      ? (record.data as Record<string, unknown>)
      : {};
  return {
    event_id: typeof record.event_id === 'string' ? record.event_id : null,
    seq: typeof record.seq === 'number' ? record.seq : null,
    conversation_id:
      typeof record.conversation_id === 'string' && record.conversation_id
        ? record.conversation_id
        : fallbackConversationId,
    turn_id: typeof record.turn_id === 'string' ? record.turn_id : null,
    type: typeof record.type === 'string' ? record.type : 'session.info',
    timestamp:
      typeof record.timestamp === 'string' ? record.timestamp : new Date().toISOString(),
    data,
  };
}

// ---------------------------------------------------------------------------
// Tauri adapter — token-safe Rust bridge -> real local PARTH/NALA runtime.
// ---------------------------------------------------------------------------

interface RustEventPayload {
  streamId: string;
  conversationId: string;
  event: unknown;
}

interface RustStreamPayload {
  streamId: string;
  conversationId: string;
  state: string;
  error: string | null;
}

// Multiple of 3 so only the final encoded chunk needs base64 padding.
const BASE64_CHUNK_SIZE = 0x6000;

export function bytesToBase64(bytes: Uint8Array): string {
  if (bytes.length === 0) return '';
  const chunks: string[] = [];
  for (let index = 0; index < bytes.length; index += BASE64_CHUNK_SIZE) {
    const end = Math.min(index + BASE64_CHUNK_SIZE, bytes.length);
    let binary = '';
    for (let offset = index; offset < end; offset += 1) {
      binary += String.fromCharCode(bytes[offset]);
    }
    chunks.push(btoa(binary));
  }
  return chunks.join('');
}

function base64ToBytes(encoded: string): Uint8Array {
  const binary = atob(encoded);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) {
    bytes[index] = binary.charCodeAt(index);
  }
  return bytes;
}

function createTauriAdapter(): BackendAdapter {
  const handlers = new Set<(event: AdapterEvent) => void>();
  const streams = new Map<string, string>();

  const dispatch = (event: AdapterEvent) => {
    for (const handler of [...handlers]) {
      try {
        handler(event);
      } catch (error) {
        console.error('Backend event handler failed', error);
      }
    }
  };

  let listenersPromise: Promise<void> | null = null;
  const ensureListeners = () => {
    if (!listenersPromise) {
      listenersPromise = (async () => {
        await listen<RustEventPayload>('runtime-event', (message) => {
          const payload = message.payload;
          if (!payload) return;
          const conversationId = String(payload.conversationId ?? '');
          // Ignore frames from a superseded stream for the same conversation.
          if (streams.get(conversationId) !== payload.streamId) return;
          const event = normalizeWireEvent(payload.event, conversationId);
          if (event) dispatch({ type: 'wire', event });
        });
        await listen<RustStreamPayload>('runtime-stream', (message) => {
          const payload = message.payload;
          if (!payload) return;
          const conversationId = String(payload.conversationId ?? '');
          if (streams.get(conversationId) !== payload.streamId) return;
          const state =
            payload.state === 'open' || payload.state === 'error' ? payload.state : 'closed';
          dispatch({
            type: 'stream',
            conversationId,
            state,
            error: typeof payload.error === 'string' ? payload.error : null,
          });
        });
      })().catch((error) => {
        listenersPromise = null;
        throw toBackendError(error, 'listener_failed');
      });
    }
    return listenersPromise;
  };

  const call = async <T,>(command: string, args?: Record<string, unknown>): Promise<T> => {
    try {
      return await invoke<T>(command, args);
    } catch (cause) {
      throw toBackendError(cause, command);
    }
  };

  return {
    kind: 'tauri',
    isMock: false,
    transportLabel: 'Local runtime bridge',

    async listConversations() {
      const response = await call<{ conversations?: unknown[] }>('runtime_conversations_list');
      return (response?.conversations ?? []).map(normalizeConversation);
    },

    async listMessages(conversationId) {
      const response = await call<{
        conversation_id?: string;
        messages?: unknown[];
        last_event_id?: string | null;
      }>('runtime_messages_list', { conversationId });
      return {
        conversation_id: response?.conversation_id ?? conversationId,
        messages: (response?.messages ?? []).map(normalizeMessage),
        last_event_id:
          typeof response?.last_event_id === 'string' ? response.last_event_id : null,
      };
    },

    async createConversation(title, agent) {
      const response = await call<unknown>('runtime_conversation_create', { title, agent });
      return { ...normalizeConversation(response), messages: [] };
    },

    async renameConversation(conversationId, title) {
      const response = await call<unknown>('runtime_conversation_rename', {
        conversationId,
        title,
      });
      return normalizeConversation(response);
    },

    async exportConversations() {
      const response = await call<Record<string, unknown>>('runtime_conversations_export');
      const conversations = Array.isArray(response?.conversations)
        ? response.conversations.map(normalizeConversation)
        : [];
      return {
        version: typeof response?.version === 'number' ? response.version : 1,
        ...(typeof response?.exported_at === 'number'
          ? { exported_at: response.exported_at }
          : {}),
        conversations,
      };
    },

    async importConversations(bundle) {
      const response = await call<Record<string, unknown>>('runtime_conversations_import', {
        bundle,
      });
      return {
        ok: response?.ok === true,
        imported: typeof response?.imported === 'number' ? response.imported : 0,
        conversations: Array.isArray(response?.conversations)
          ? response.conversations.map(normalizeConversation)
          : [],
      };
    },

    async deleteConversation(conversationId) {
      await call('runtime_conversation_delete', { conversationId });
    },

    async sendMessage({ conversationId, text, userMessageId, assistantMessageId, attachments }) {
      const args: Record<string, unknown> = {
        conversationId,
        text,
        userMessageId,
        assistantMessageId,
      };
      if (attachments && attachments.length > 0) {
        args.attachments = attachments.map((attachment) => ({
          id: attachment.id,
          kind: attachment.kind,
          name: attachment.name,
        }));
      }
      const response = await call<Record<string, unknown>>('runtime_message_send', args);
      if (!response || response.accepted !== true || typeof response.turn_id !== 'string') {
        throw new BackendError('The runtime did not accept the message.', 'invalid_response');
      }
      return {
        accepted: true,
        conversation_id: String(response.conversation_id ?? conversationId),
        turn_id: response.turn_id,
        agent: normalizeAgent(response.agent),
        user_message_id: String(response.user_message_id ?? userMessageId),
        assistant_message_id: String(response.assistant_message_id ?? assistantMessageId),
        stream_url: String(response.stream_url ?? ''),
      };
    },

    async uploadAttachment(name, base64) {
      const response = await call<unknown>('runtime_attachment_upload', { name, data: base64 });
      return normalizeAttachmentUpload(response);
    },

    async getAttachment(attachmentId) {
      const response = await call<Record<string, unknown>>('runtime_attachment_get', {
        attachmentId,
      });
      const encoded = typeof response?.data === 'string' ? response.data : '';
      if (!encoded) {
        throw new BackendError('The runtime returned no image data.', 'invalid_response');
      }
      const bytes = base64ToBytes(encoded);
      const mime =
        typeof response?.mime === 'string' && response.mime ? response.mime : 'image/png';
      return {
        blob: new Blob([bytes.buffer as ArrayBuffer], { type: mime }),
        mime,
        bytes: bytes.byteLength,
      };
    },

    async studyState() {
      const response = await call<unknown>('runtime_study_get');
      return normalizeStudyState(response);
    },

    async studyAction(action, payload) {
      const response = await call<unknown>('runtime_study_action', {
        action,
        payload: payload ?? {},
      });
      return normalizeStudyActionResult(response);
    },

    async listModels() {
      const response = await call<unknown>('runtime_models_list');
      return normalizeModelsState(response);
    },

    async setModel(model) {
      const response = await call<Record<string, unknown>>('runtime_model_set', { model });
      const chosen = typeof response?.model === 'string' ? response.model : model;
      return {
        ok: response?.ok !== false,
        model: chosen,
        current: typeof response?.current === 'string' ? response.current : chosen,
      };
    },

    async unloadModel() {
      const response = await call<unknown>('runtime_model_unload');
      return normalizeModelUnload(response);
    },

    async getSettings() {
      const response = await call<unknown>('runtime_settings_get');
      return normalizeRuntimeSettings(response);
    },

    async updateSettings(update) {
      const args: Record<string, unknown> = {};
      if (typeof update.tools === 'boolean') args.tools = update.tools;
      if (typeof update.think === 'boolean') args.think = update.think;
      const response = await call<unknown>('runtime_settings_update', args);
      return normalizeRuntimeSettings(response);
    },

    async cancelTurn(turnId) {
      await call('runtime_turn_cancel', { turnId });
    },

    async resolveApproval(approvalId, decision) {
      await call('runtime_approval_resolve', { approvalId, decision });
    },

    async openStream(conversationId, afterEventId) {
      await ensureListeners();
      const previous = streams.get(conversationId);
      const streamId = makeId('stream');
      streams.set(conversationId, streamId);
      if (previous) {
        // Let the shell close the superseded reader; Rust also replaces any
        // reader for the same conversation.
        void call('runtime_stream_stop', { streamId: previous }).catch(() => {});
      }
      try {
        await call('runtime_stream_start', {
          conversationId,
          streamId,
          afterEventId: afterEventId ?? null,
        });
      } catch (error) {
        if (streams.get(conversationId) === streamId) streams.delete(conversationId);
        throw error;
      }
    },

    async closeStream(conversationId) {
      const streamId = streams.get(conversationId);
      streams.delete(conversationId);
      if (!streamId) return;
      try {
        await call('runtime_stream_stop', { streamId });
      } catch {
        // The runtime may already be gone; closing is best-effort.
      }
    },

    async health() {
      const response = await call<unknown>('runtime_health');
      return normalizeHealth(response);
    },

    async voiceStatus() {
      const response = await call<unknown>('runtime_voice_status');
      return normalizeVoiceStatus(response);
    },

    async voiceTranscribe(pcm) {
      const audioBase64 = bytesToBase64(new Uint8Array(pcm));
      const response = await call<Record<string, unknown>>('runtime_voice_transcribe', {
        audioBase64,
      });
      const text = typeof response?.text === 'string' ? response.text : '';
      const transcription: VoiceTranscription = { text };
      if (typeof response?.model === 'string') transcription.model = response.model;
      if (typeof response?.label === 'string') transcription.label = response.label;
      if (typeof response?.duration_seconds === 'number') {
        transcription.duration_seconds = response.duration_seconds;
      }
      if (typeof response?.elapsed_ms === 'number') {
        transcription.elapsed_ms = response.elapsed_ms;
      }
      return transcription;
    },

    async voiceSpeak(text) {
      const response = await call<Record<string, unknown>>('runtime_voice_speak', { text });
      const encoded = typeof response?.audioBase64 === 'string' ? response.audioBase64 : '';
      if (!encoded) {
        throw new BackendError('The runtime returned no speech audio.', 'invalid_response');
      }
      const bytes = base64ToBytes(encoded);
      const mime = typeof response?.mime === 'string' ? response.mime : 'audio/wav';
      return {
        blob: new Blob([bytes.buffer as ArrayBuffer], { type: mime }),
        mime,
        bytes: bytes.byteLength,
      };
    },

    async voiceInstall(component) {
      const response = await call<Record<string, unknown>>('runtime_voice_install', {
        component,
      });
      if (!response?.status || typeof response.status !== 'object') {
        throw new BackendError('The runtime did not report voice install status.', 'invalid_response');
      }
      return normalizeVoiceStatus(response.status);
    },

    async onEvent(handler) {
      await ensureListeners();
      handlers.add(handler);
      return () => {
        handlers.delete(handler);
      };
    },
  };
}

// ---------------------------------------------------------------------------
// Browser preview adapter — an explicitly labeled in-page mock. Never used
// inside the Tauri desktop shell. Emits the same wire-event shapes as the
// real runtime so the UI's streaming/tool/cancel code paths are exercised.
// ---------------------------------------------------------------------------

function mockReply(agent: AgentId, prompt: string): string {
  const name = agent === 'nala' ? 'NALA' : 'PARTH';
  const snippet = prompt.split(/\s+/).filter(Boolean).join(' ').slice(0, 120);
  return [
    `Here's a **mock reply from ${name}** to your message:`,
    '',
    `> ${snippet}`,
    '',
    `This response comes from YUKTEVA's browser preview mock, so no model was called and nothing left your machine. In the desktop app, the real ${name} runtime streams its answer into this same view.`,
    '',
    '```ts',
    '// browser preview mock — clearly labeled, never presented as real',
    'const runtime = "mock";',
    'export const ready = runtime !== "real";',
    '```',
    '',
    '- **Streaming** works end to end',
    '- **Markdown and code** render with copy support',
    '- **Errors** surface honestly instead of faking success',
  ].join('\n');
}

interface MockTurn {
  conversationId: string;
  messageId: string;
  timers: number[];
  cancelled: boolean;
}

function createBrowserAdapter(): BackendAdapter {
  const now = Math.floor(Date.now() / 1000);
  const handlers = new Set<(event: AdapterEvent) => void>();
  const conversations = new Map<string, Conversation>();
  const activeTurns = new Map<string, MockTurn>();
  let mockSettings: RuntimeSettings = {
    ok: true,
    tools: true,
    think: false,
    model: 'mock-preview (simulated)',
  };

  const dispatch = (event: AdapterEvent) => {
    for (const handler of [...handlers]) handler(event);
  };

  const emitWire = (event: WireEvent) => {
    dispatch({ type: 'wire', event });
  };

  const wire = (
    conversationId: string,
    turnId: string,
    type: string,
    data: Record<string, unknown>,
  ): WireEvent => ({
    event_id: null,
    seq: null,
    conversation_id: conversationId,
    turn_id: turnId,
    type,
    timestamp: new Date().toISOString(),
    data,
  });

  const seed: Conversation[] = [
    {
      id: 'conv-browser-arch',
      title: 'System architecture',
      agent: 'parth',
      created_at: now - 420,
      updated_at: now - 400,
      preview: 'YUKTEVA is split into three layers…',
      message_count: 2,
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
            '> The desktop shell only talks to a replaceable backend boundary, so the browser preview mock can be swapped for the real local runtime without touching the UI.',
          ].join('\n'),
          status: 'done',
          attachments: [],
          created_at: now - 400,
          usage: {
            prompt_tokens: 6120,
            completion_tokens: 184,
            context_limit: 32768,
            remaining_tokens: 26648,
            percent: 18.7,
            estimated: true,
            model: 'simulated (not a real model)',
          },
        },
      ],
    },
    {
      id: 'conv-browser-build',
      title: 'Windows release pipeline',
      agent: 'nala',
      created_at: now - 960,
      updated_at: now - 940,
      preview: 'Use the local runtime sidecar and a per-user installer…',
      message_count: 2,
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
            'Ship a per-user installer that bundles the desktop shell and the local runtime sidecar:',
            '',
            '```powershell',
            'python scripts/build_installer.py',
            '```',
            '',
            '- `yukteva.exe` — the standalone desktop binary',
            '- `runtime/yukteva-runtime.exe` — the bundled PARTH/NALA runtime',
            '- No admin prompt, and your local conversations stay on this machine',
          ].join('\n'),
          status: 'done',
          attachments: [],
          created_at: now - 940,
          usage: {
            prompt_tokens: 4310,
            completion_tokens: 152,
            context_limit: 25600,
            remaining_tokens: 21290,
            percent: 16.8,
            estimated: true,
            model: 'simulated (not a real model)',
          },
        },
      ],
    },
  ];
  for (const conversation of seed) {
    conversations.set(conversation.id, {
      ...conversation,
      messages: conversation.messages.map(normalizeMessage),
    });
  }

  const findConversation = (conversationId: string): Conversation => {
    const conversation = conversations.get(conversationId);
    if (!conversation) throw new BackendError('Conversation not found', 'conversation_not_found');
    return conversation;
  };

  return {
    kind: 'browser',
    isMock: true,
    transportLabel: 'Browser preview (mock)',

    async listConversations() {
      return [...conversations.values()]
        .map((conversation) => ({
          ...conversation,
          messages: conversation.messages.map((message) => ({ ...message })),
        }))
        .sort((a, b) => b.updated_at - a.updated_at);
    },

    async listMessages(conversationId) {
      const conversation = findConversation(conversationId);
      return {
        conversation_id: conversationId,
        messages: conversation.messages.map((message) => ({ ...message })),
        last_event_id: null,
      };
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
        preview: '',
        message_count: 0,
      };
      conversations.set(conversation.id, conversation);
      return { ...conversation, messages: [] };
    },

    async renameConversation(conversationId, title) {
      const conversation = findConversation(conversationId);
      conversation.title = title.trim().slice(0, 200) || 'New conversation';
      return {
        ...conversation,
        messages: conversation.messages.map((message) => ({ ...message })),
      };
    },

    async exportConversations() {
      const list = [...conversations.values()]
        .map((conversation) => ({
          ...conversation,
          messages: conversation.messages.map((message) => ({ ...message })),
        }))
        .sort((a, b) => b.updated_at - a.updated_at);
      return {
        version: 1,
        exported_at: Math.floor(Date.now() / 1000),
        conversations: list,
      };
    },

    async importConversations(bundle) {
      const timestamp = Math.floor(Date.now() / 1000);
      const imported: Conversation[] = [];
      for (const entry of bundle.conversations ?? []) {
        if (!entry || typeof entry !== 'object') continue;
        const raw = entry as Partial<Conversation>;
        const agent: AgentId = raw.agent === 'nala' ? 'nala' : 'parth';
        const messages: Message[] = (Array.isArray(raw.messages) ? raw.messages : []).map(
          (rawMessage, index) => {
            const source = (rawMessage && typeof rawMessage === 'object' ? rawMessage : {}) as Partial<Message>;
            const role: MessageRole =
              source.role === 'assistant' || source.role === 'system' ? source.role : 'user';
            const content = typeof source.content === 'string' ? source.content : '';
            const status: MessageStatus =
              source.status === 'error' || source.status === 'stopped'
                ? source.status
                : content.trim()
                  ? 'done'
                  : 'error';
            const attachments = Array.isArray(source.attachments)
              ? source.attachments
                  .map((attachment) => normalizeAttachment(attachment))
                  .filter((attachment): attachment is Attachment => attachment !== null)
              : [];
            const message: Message = {
              id: makeId('msg-mock'),
              role,
              content,
              status,
              attachments,
              created_at:
                typeof source.created_at === 'number' ? source.created_at : timestamp + index,
            };
            const usage = normalizeUsage(source.usage);
            if (usage) message.usage = usage;
            if (status === 'error') {
              message.error =
                typeof source.error === 'string' && source.error.trim()
                  ? source.error.slice(0, 500)
                  : 'Imported as an incomplete message.';
            }
            return message;
          },
        );
        const conversation: Conversation = {
          id: makeId('conv-browser'),
          title:
            typeof raw.title === 'string' && raw.title.trim()
              ? raw.title.trim().slice(0, 200)
              : 'New conversation',
          agent,
          messages,
          created_at: typeof raw.created_at === 'number' ? raw.created_at : timestamp,
          updated_at: typeof raw.updated_at === 'number' ? raw.updated_at : timestamp,
          preview: messages.reduce(
            (preview, message) =>
              message.content.trim() ? message.content.replace(/\s+/g, ' ').trim().slice(0, 160) : preview,
            '',
          ),
          message_count: messages.length,
        };
        conversations.set(conversation.id, conversation);
        imported.push({ ...conversation, messages: conversation.messages.map((m) => ({ ...m })) });
      }
      return { ok: true, imported: imported.length, conversations: imported };
    },

    async deleteConversation(conversationId) {
      if (!conversations.has(conversationId)) {
        throw new BackendError('Conversation not found', 'conversation_not_found');
      }
      for (const [turnId, turn] of activeTurns) {
        if (turn.conversationId !== conversationId) continue;
        turn.cancelled = true;
        for (const timer of turn.timers) window.clearTimeout(timer);
        activeTurns.delete(turnId);
      }
      conversations.delete(conversationId);
    },

    async sendMessage({ conversationId, text, userMessageId, assistantMessageId, attachments }) {
      const conversation = findConversation(conversationId);
      const timestamp = Math.floor(Date.now() / 1000);
      const trimmed = text.trim();
      const turnId = makeId('turn-mock');
      const storedAttachments = (attachments ?? []).map((attachment) => ({ ...attachment }));
      const attachmentLabel = storedAttachments[0]?.name ?? null;
      const previewText = trimmed || (attachmentLabel ? `Image: ${attachmentLabel}` : '');

      const userMessage: Message = {
        id: userMessageId,
        role: 'user',
        content: trimmed,
        status: 'done',
        attachments: storedAttachments,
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
        conversation.title = (previewText || 'New conversation').slice(0, 48);
      }
      conversation.updated_at = timestamp;
      conversation.preview = previewText.slice(0, 160);
      conversation.message_count = conversation.messages.length;

      const reply =
        mockReply(conversation.agent, trimmed || `[image: ${attachmentLabel ?? 'attachment'}]`) +
        (storedAttachments.length > 0
          ? '\n\n_Image attachments are not uploaded or read in the browser preview mock._'
          : '');
      const mockPromptTokens = 900 + Math.ceil(trimmed.length / 4);
      const mockContextLimit = 32768;
      const mockUsage: MessageUsage = {
        prompt_tokens: mockPromptTokens,
        completion_tokens: Math.ceil(reply.length / 4),
        context_limit: mockContextLimit,
        remaining_tokens: Math.max(0, mockContextLimit - mockPromptTokens),
        percent:
          Math.round(
            Math.min(100, (mockPromptTokens / mockContextLimit) * 100) * 10,
          ) / 10,
        estimated: true,
        model: 'simulated (not a real model)',
      };
      const chars = Array.from(reply);
      const chunkSize = 3;
      let cursor = 0;
      const turn: MockTurn = {
        conversationId,
        messageId: assistantMessageId,
        timers: [],
        cancelled: false,
      };
      activeTurns.set(turnId, turn);

      emitWire(wire(conversationId, turnId, 'turn.start', { agent: conversation.agent }));

      const tick = () => {
        if (turn.cancelled) return;
        if (cursor >= chars.length) {
          assistantMessage.content = reply;
          assistantMessage.status = 'done';
          assistantMessage.usage = mockUsage;
          conversation.updated_at = Math.floor(Date.now() / 1000);
          conversation.preview = reply.replace(/\s+/g, ' ').slice(0, 160);
          activeTurns.delete(turnId);
          emitWire(wire(conversationId, turnId, 'message.done', {
            message_id: assistantMessageId,
            reply,
            usage: mockUsage,
          }));
          return;
        }
        const delta = chars.slice(cursor, cursor + chunkSize).join('');
        cursor += chunkSize;
        assistantMessage.content += delta;
        conversation.updated_at = Math.floor(Date.now() / 1000);
        emitWire(wire(conversationId, turnId, 'message.delta', {
          message_id: assistantMessageId,
          text: delta,
        }));
        turn.timers.push(window.setTimeout(tick, 14));
      };
      turn.timers.push(window.setTimeout(tick, 220));

      return {
        accepted: true,
        conversation_id: conversationId,
        turn_id: turnId,
        agent: conversation.agent,
        user_message_id: userMessageId,
        assistant_message_id: assistantMessageId,
        stream_url: `/v1/conversations/${conversationId}/events`,
      };
    },

    async uploadAttachment() {
      throw new BackendError(
        'Image uploads are only available in the desktop app with the local runtime.',
        'mock_preview',
      );
    },

    async getAttachment() {
      throw new BackendError(
        'Attachments are only available in the desktop app with the local runtime.',
        'mock_preview',
      );
    },

    async studyState() {
      return { ok: true, subjects: [] };
    },

    async studyAction() {
      throw new BackendError(
        'Study workspaces are only available in the desktop app with the local runtime.',
        'mock_preview',
      );
    },

    async listModels() {
      return {
        ok: true,
        models: [],
        current: 'mock-preview (simulated)',
      };
    },

    async setModel() {
      throw new BackendError(
        'Models can only be switched in the desktop app with the local runtime.',
        'mock_preview',
      );
    },

    async unloadModel() {
      return {
        ok: true,
        pending: false,
        message: 'Browser preview mock — nothing to unload.',
      };
    },

    async getSettings() {
      return { ...mockSettings };
    },

    async updateSettings(update) {
      mockSettings = {
        ...mockSettings,
        tools: typeof update.tools === 'boolean' ? update.tools : mockSettings.tools,
        think: typeof update.think === 'boolean' ? update.think : mockSettings.think,
      };
      return { ...mockSettings };
    },

    async cancelTurn(turnId) {
      const turn = activeTurns.get(turnId);
      if (!turn || turn.cancelled) return;
      turn.cancelled = true;
      for (const timer of turn.timers) window.clearTimeout(timer);
      activeTurns.delete(turnId);
      const conversation = conversations.get(turn.conversationId);
      const message = conversation?.messages.find((item) => item.id === turn.messageId);
      if (message) {
        message.status = 'stopped';
        message.content = message.content.trim();
      }
      emitWire(wire(turn.conversationId, turnId, 'turn.cancelled', {
        message_id: turn.messageId,
        reason: 'user_cancelled',
      }));
    },

    async resolveApproval() {
      throw new BackendError(
        'Approvals are only available in the desktop app with the local runtime.',
        'mock_preview',
      );
    },

    async openStream() {
      // The mock has no SSE stream; events are dispatched directly.
    },

    async closeStream() {
      // Nothing to close for the in-page mock.
    },

    async health() {
      return {
        status: 'ok',
        version: 'browser-preview',
        protocol_version: 1,
        phase: 4,
        mock: true,
        turns_available: true,
        agents: {
          parth: { available: true, reason: 'mock_preview', model: 'simulated (not a real model)' },
          nala: { available: true, reason: 'mock_preview', model: 'simulated (not a real model)' },
        },
      };
    },

    async voiceStatus() {
      return {
        tier: 'lightweight',
        engine: { name: 'sherpa-onnx', available: false, reason: 'mock_preview' },
        stt: {
          available: false,
          installed: false,
          reason: 'mock_preview',
          model: 'moonshine-tiny-en-quantized',
          label: 'Moonshine tiny.en (quantized)',
        },
        tts: {
          available: false,
          installed: false,
          reason: 'mock_preview',
          model: 'piper-en_US-amy-low-int8',
          label: 'Piper en_US amy-low (int8)',
        },
        install: {
          active: false,
          component: null,
          phase: 'idle',
          downloaded: 0,
          total: 0,
          percent: 0,
          current: null,
          error: null,
        },
        limits: { max_audio_seconds: 60, max_text_chars: 4000, sample_rate: 16000 },
      };
    },

    async voiceTranscribe() {
      throw new BackendError(
        'Speech input is only available in the desktop app with the local runtime.',
        'mock_preview',
      );
    },

    async voiceSpeak() {
      throw new BackendError(
        'Spoken replies are only available in the desktop app with the local runtime.',
        'mock_preview',
      );
    },

    async voiceInstall() {
      throw new BackendError(
        'Voice models can only be installed by the desktop app runtime.',
        'mock_preview',
      );
    },

    async onEvent(handler) {
      handlers.add(handler);
      return () => {
        handlers.delete(handler);
      };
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
