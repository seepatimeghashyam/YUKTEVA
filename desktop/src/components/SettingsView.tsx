import { useEffect, useState } from 'react';
import {
  AlertTriangle,
  ArrowLeft,
  Check,
  Cpu,
  Download,
  Keyboard,
  Loader2,
  Mic,
  Palette,
  Power,
  Radio,
  RefreshCw,
  RotateCw,
  Volume2,
} from 'lucide-react';
import { AGENTS, AGENT_ORDER, type AgentId } from '../lib/agents';
import type {
  ConnectionStatus,
  RuntimeHealth,
  VoiceComponent,
  VoiceStatus,
} from '../lib/backend';
import { RUNTIME_STATE_LABELS, type RuntimeStatus } from '../lib/runtime';
import type { Theme } from '../lib/theme';
import type { RuntimeSettingsController } from '../lib/useRuntimeSettings';
import { formatVoiceBytes } from '../lib/voice';
import { AgentAvatar, YuktevaMark } from './Logo';

interface SettingsViewProps {
  theme: Theme;
  onThemeChange: (theme: Theme) => void;
  activeAgent: AgentId;
  onSelectAgent: (agent: AgentId) => void;
  connectionStatus: ConnectionStatus;
  connectionError: string | null;
  onRetryConnection: () => void;
  onBack: () => void;
  transportLabel: string;
  isMock?: boolean;
  health?: RuntimeHealth | null;
  healthError?: string | null;
  runtime: RuntimeStatus | null;
  runtimeError: string | null;
  runtimeRestarting: boolean;
  runtimeSupported: boolean;
  onRestartRuntime: () => void;
  voice?: VoiceStatus | null;
  voiceError?: string | null;
  voiceLoading?: boolean;
  autoRead?: boolean;
  onToggleAutoRead?: (value: boolean) => void;
  onInstallVoice?: (component: VoiceComponent) => void;
  onRefreshVoice?: () => void;
  modelSettings?: RuntimeSettingsController;
}

const SHORTCUTS: Array<{ label: string; keys: string[] }> = [
  { label: 'New conversation', keys: ['Ctrl', 'N'] },
  { label: 'Collapse or show sidebar', keys: ['Ctrl', 'B'] },
  { label: 'Switch to PARTH', keys: ['Ctrl', '1'] },
  { label: 'Switch to NALA', keys: ['Ctrl', '2'] },
  { label: 'Open or close settings', keys: ['Ctrl', ','] },
  { label: 'Send message', keys: ['Enter'] },
  { label: 'New line in message', keys: ['Shift', 'Enter'] },
  { label: 'Close settings', keys: ['Esc'] },
];

export function SettingsView({
  theme,
  onThemeChange,
  activeAgent,
  onSelectAgent,
  connectionStatus,
  connectionError,
  onRetryConnection,
  onBack,
  transportLabel,
  isMock = true,
  health = null,
  healthError = null,
  runtime,
  runtimeError,
  runtimeRestarting,
  runtimeSupported,
  onRestartRuntime,
  voice = null,
  voiceError = null,
  voiceLoading = false,
  autoRead = false,
  onToggleAutoRead,
  onInstallVoice,
  onRefreshVoice,
  modelSettings,
}: SettingsViewProps) {
  const adapterBadge =
    connectionStatus === 'error'
      ? { label: 'Offline', classes: 'border-danger/25 bg-danger/10 text-danger' }
      : connectionStatus === 'loading'
        ? { label: 'Connecting', classes: 'border-line-strong bg-surface-2 text-ink-2' }
        : isMock
          ? { label: 'Preview mock', classes: 'border-gold/25 bg-gold/10 text-gold' }
          : { label: 'Connected', classes: 'border-teal/25 bg-teal/10 text-teal' };

  const sidecarBadge = runtime
    ? runtime.status === 'ready'
      ? { label: RUNTIME_STATE_LABELS[runtime.status], classes: 'border-teal/25 bg-teal/10 text-teal' }
      : runtime.status === 'error'
        ? { label: RUNTIME_STATE_LABELS[runtime.status], classes: 'border-danger/25 bg-danger/10 text-danger' }
        : runtime.status === 'stopped'
          ? { label: RUNTIME_STATE_LABELS[runtime.status], classes: 'border-line-strong bg-surface-2 text-ink-2' }
          : { label: RUNTIME_STATE_LABELS[runtime.status], classes: 'border-gold/25 bg-gold/10 text-gold' }
    : { label: runtimeSupported ? 'Loading' : 'Preview only', classes: 'border-line-strong bg-surface-2 text-ink-2' };

  const sidecarDescription = (() => {
    if (!runtimeSupported) {
      return 'The bundled runtime starts only inside the desktop app. This browser preview uses the in-page mock adapter.';
    }
    if (runtimeError) {
      return 'The desktop shell could not query the runtime supervisor.';
    }
    if (!runtime) {
      return 'Waiting for the runtime supervisor to report status.';
    }
    switch (runtime.status) {
      case 'ready':
        return runtime.turnsAvailable
          ? 'The sidecar is running on loopback, authenticated, and serving real PARTH and NALA turns.'
          : 'The sidecar is running on loopback and authenticated, but neither agent could be loaded. Details are listed below.';
      case 'starting':
        return 'Launching the bundled runtime hidden after the main window appeared.';
      case 'restarting':
        return 'The supervisor is restarting the runtime after an unexpected exit or failed health check.';
      case 'error':
        return 'The runtime sidecar could not stay healthy. Details are reported below; use Restart to try again.';
      case 'stopped':
        return runtime.endpoint ? 'The sidecar has stopped.' : 'The runtime sidecar is not running.';
    }
  })();

  const restartDisabled =
    !runtimeSupported ||
    runtimeRestarting ||
    runtime?.status === 'starting' ||
    runtime?.status === 'restarting';

  return (
    <main className="chat-canvas-parth flex h-full min-w-0 flex-1 flex-col">
      <header className="flex h-[56px] shrink-0 items-center gap-3 border-b border-line bg-bg px-5">
        <button
          type="button"
          onClick={onBack}
          aria-label="Back to chats"
          className="grid h-8 w-8 place-items-center rounded-lg text-ink-2 transition-colors duration-150 hover:bg-surface-2 hover:text-ink active:scale-95"
        >
          <ArrowLeft className="h-4 w-4" />
        </button>
        <h1 className="font-display text-[14px] font-semibold tracking-[-0.01em] text-ink">
          Settings
        </h1>
        <span className="ml-auto text-[11px] text-ink-3">Changes apply immediately</span>
      </header>

      <div className="scroll-stable min-h-0 flex-1 overflow-y-auto">
        <div className="view-enter mx-auto w-full max-w-[720px] space-y-8 px-6 py-7">
          {/* Appearance */}
          <section aria-labelledby="settings-appearance">
            <div className="mb-3 flex items-start gap-2.5">
              <Palette className="mt-0.5 h-4 w-4 shrink-0 text-ink-3" />
              <div>
                <h2
                  id="settings-appearance"
                  className="font-display text-[13px] font-semibold text-ink"
                >
                  Appearance
                </h2>
                <p className="mt-0.5 text-[12px] text-ink-3">
                  Pick the palette that feels right on this device.
                </p>
              </div>
            </div>

            <div className="rounded-2xl border border-line bg-surface/70 p-4">
              <div className="mb-3 flex items-center justify-between gap-3">
                <div>
                  <div className="text-[13px] font-medium text-ink">Theme</div>
                  <div className="mt-0.5 text-[11.5px] text-ink-3">
                    Obsidian is made for long sessions in the dark; Ivory is softer in daylight.
                  </div>
                </div>
                <span className="hidden shrink-0 rounded-full border border-line bg-surface-2 px-2 py-0.5 text-[10.5px] font-medium text-ink-2 sm:inline-flex">
                  {theme === 'dark' ? 'Obsidian' : 'Ivory'}
                </span>
              </div>

              <div className="grid grid-cols-2 gap-3">
                <ThemeTile
                  name="Obsidian"
                  hint="Deep dark · default"
                  selected={theme === 'dark'}
                  onSelect={() => onThemeChange('dark')}
                  variant="dark"
                />
                <ThemeTile
                  name="Ivory"
                  hint="Clean daylight"
                  selected={theme === 'light'}
                  onSelect={() => onThemeChange('light')}
                  variant="light"
                />
              </div>
            </div>
          </section>

          {/* Agents */}
          <section aria-labelledby="settings-agents">
            <div className="mb-3">
              <h2 id="settings-agents" className="font-display text-[13px] font-semibold text-ink">
                Agents
              </h2>
              <p className="mt-0.5 text-[12px] text-ink-3">
                PARTH reasons and researches; NALA builds and works with tools. The active agent
                owns the workspace on the left.
              </p>
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              {AGENT_ORDER.map((agent) => {
                const meta = AGENTS[agent];
                const selected = agent === activeAgent;
                const isParth = agent === 'parth';
                const selectedClasses = isParth
                  ? 'border-gold/45 bg-gold/[0.06] shadow-[0_0_0_1px_rgba(226,163,85,0.12)]'
                  : 'border-teal/45 bg-teal/[0.06] shadow-[0_0_0_1px_rgba(88,184,177,0.12)]';
                const checkClasses = isParth
                  ? 'border-gold bg-gold text-bg'
                  : 'border-teal bg-teal text-bg';

                return (
                  <button
                    key={agent}
                    type="button"
                    onClick={() => onSelectAgent(agent)}
                    aria-pressed={selected}
                    className={`flex flex-col rounded-2xl border p-4 text-left transition-all duration-200 active:scale-[0.995] ${
                      selected
                        ? selectedClasses
                        : 'border-line bg-surface/70 hover:border-line-strong hover:bg-surface-2/70'
                    }`}
                  >
                    <div className="flex items-start justify-between gap-3">
                      <AgentAvatar agent={agent} size="lg" />
                      <span
                        className={`grid h-5 w-5 place-items-center rounded-full border transition-colors ${
                          selected ? checkClasses : 'border-line-strong text-transparent'
                        }`}
                      >
                        {selected && <Check className="h-3 w-3" strokeWidth={3} />}
                      </span>
                    </div>
                    <div className="mt-3 flex items-center gap-2">
                      <span className="font-display text-[14px] font-semibold tracking-[0.06em] text-ink">
                        {meta.name}
                      </span>
                      <span className="text-[9.5px] font-semibold uppercase tracking-[0.14em] text-ink-3">
                        {meta.tagline}
                      </span>
                    </div>
                    <p className="mt-2 flex-1 text-[12px] leading-relaxed text-ink-2">
                      {meta.description}
                    </p>
                    <div className="mt-3 flex items-center justify-between text-[11px] text-ink-3">
                      <span className={selected ? (isParth ? 'text-gold' : 'text-teal') : ''}>
                        {selected ? 'Active agent' : 'Set as active'}
                      </span>
                      <span className="kbd">{meta.shortcut}</span>
                    </div>
                  </button>
                );
              })}
            </div>

            <div className="mt-3 flex items-start gap-3 rounded-xl border border-line bg-surface/50 px-4 py-3">
              <span
                className={`mt-[7px] h-1.5 w-1.5 shrink-0 rounded-full ${
                  isMock ? 'bg-gold' : health?.turns_available ? 'bg-ok' : 'bg-ink-3'
                }`}
              />
              <p className="min-w-0 break-words text-[12px] leading-relaxed text-ink-2">
                {isMock ? (
                  <>
                    <span className="font-medium text-ink">Preview models.</span> This browser
                    preview uses simulated replies — no model is configured or called. Open the
                    desktop app to run the local PARTH and NALA models.
                  </>
                ) : health ? (
                  <>
                    <span className="font-medium text-ink">Local models.</span>{' '}
                    {AGENT_ORDER.map((agent, index) => {
                      const info = health.agents[agent];
                      return (
                        <span key={agent}>
                          {index > 0 && ' · '}
                          <span className="font-medium text-ink">{AGENTS[agent].name}</span>{' '}
                          {info.available
                            ? (info.model ?? 'model configured')
                            : `unavailable (${info.detail ?? info.reason})`}
                        </span>
                      );
                    })}
                  </>
                ) : (
                  <>
                    <span className="font-medium text-ink">Models are reported by the runtime.</span>{' '}
                    Connect to the local runtime to see which local model each agent uses.
                  </>
                )}
              </p>
            </div>
          </section>

          {/* Runtime */}
          <section aria-labelledby="settings-runtime">
            <div className="mb-3 flex items-start gap-2.5">
              <Radio className="mt-0.5 h-4 w-4 shrink-0 text-ink-3" />
              <div>
                <h2 id="settings-runtime" className="font-display text-[13px] font-semibold text-ink">
                  Runtime
                </h2>
                <p className="mt-0.5 text-[12px] text-ink-3">
                  What is answering right now, and what is not.
                </p>
              </div>
            </div>

            <div className="overflow-hidden rounded-2xl border border-line bg-surface/70">
              <div className="flex items-start gap-3.5 px-4 py-4">
                <span
                  className={`grid h-9 w-9 shrink-0 place-items-center rounded-xl border ${
                    isMock
                      ? 'border-gold/25 bg-gold/10 text-gold'
                      : 'border-teal/25 bg-teal/10 text-teal'
                  }`}
                >
                  <Radio className="h-4 w-4" />
                </span>
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-[13px] font-medium text-ink">
                      {isMock ? 'Browser preview mock' : 'Local runtime adapter'}
                    </span>
                    <span
                      className={`rounded-full border px-2 py-0.5 text-[9.5px] font-semibold uppercase tracking-[0.12em] ${adapterBadge.classes}`}
                    >
                      {adapterBadge.label}
                    </span>
                  </div>
                  <p className="mt-1.5 text-[12px] leading-relaxed text-ink-2">
                    {isMock
                      ? 'No runtime is connected in the browser preview. Replies, streaming, tool activity, approvals and errors are simulated in the page; mock output is labeled everywhere and never presented as real model output.'
                      : 'The desktop shell talks to the bundled PARTH/NALA runtime through a token-safe Rust bridge on loopback. The bearer token never leaves the shell. Streaming, tool activity and approvals are live.'}
                  </p>
                </div>
              </div>

              <dl className="grid grid-cols-1 gap-px border-t border-line bg-line sm:grid-cols-3">
                <div className="bg-surface px-4 py-3">
                  <dt className="text-[9.5px] font-semibold uppercase tracking-[0.14em] text-ink-3">
                    Transport
                  </dt>
                  <dd className="mt-1 text-[12.5px] text-ink">{transportLabel}</dd>
                </div>
                <div className="bg-surface px-4 py-3">
                  <dt className="text-[9.5px] font-semibold uppercase tracking-[0.14em] text-ink-3">
                    Mode
                  </dt>
                  <dd className="mt-1 text-[12.5px] text-ink">
                    {isMock ? 'Mock preview' : 'Local runtime'}
                  </dd>
                </div>
                <div className="bg-surface px-4 py-3">
                  <dt className="text-[9.5px] font-semibold uppercase tracking-[0.14em] text-ink-3">
                    Real backend
                  </dt>
                  <dd className="mt-1 text-[12.5px] text-ink-2">
                    {isMock
                      ? 'Not connected (preview only)'
                      : connectionStatus === 'ready'
                        ? 'Connected'
                        : connectionStatus === 'loading'
                          ? 'Connecting'
                          : 'Offline'}
                  </dd>
                </div>
              </dl>

              {connectionStatus === 'error' && (
                <div className="flex flex-wrap items-center gap-3 border-t border-danger/20 bg-danger/10 px-4 py-3">
                  <AlertTriangle className="h-4 w-4 shrink-0 text-danger" />
                  <div className="min-w-0 flex-1">
                    <p className="text-[12px] font-medium text-danger">Runtime offline</p>
                    <p className="mt-0.5 break-words text-[11.5px] text-danger/85">
                      {connectionError || 'The backend boundary did not answer.'}
                    </p>
                  </div>
                  <button
                    type="button"
                    onClick={onRetryConnection}
                    className="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg border border-danger/30 bg-danger/10 px-3 text-[11.5px] font-medium text-danger transition-colors hover:bg-danger/20 active:scale-95"
                  >
                    <RotateCw className="h-3.5 w-3.5" />
                    Retry
                  </button>
                </div>
              )}
            </div>

            <div className="mt-3 overflow-hidden rounded-2xl border border-line bg-surface/70">
              <div className="flex items-start gap-3.5 px-4 py-4">
                <span
                  className={`grid h-9 w-9 shrink-0 place-items-center rounded-xl border ${
                    runtime?.status === 'ready'
                      ? 'border-teal/25 bg-teal/10 text-teal'
                      : runtime?.status === 'error'
                        ? 'border-danger/25 bg-danger/10 text-danger'
                        : 'border-line-strong bg-surface-2 text-ink-2'
                  }`}
                >
                  <Radio className="h-4 w-4" />
                </span>
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-[13px] font-medium text-ink">Runtime sidecar</span>
                    <span
                      className={`rounded-full border px-2 py-0.5 text-[9.5px] font-semibold uppercase tracking-[0.12em] ${sidecarBadge.classes}`}
                    >
                      {sidecarBadge.label}
                    </span>
                  </div>
                  <p className="mt-1.5 text-[12px] leading-relaxed text-ink-2">
                    {sidecarDescription}
                  </p>
                </div>
                <button
                  type="button"
                  onClick={onRestartRuntime}
                  disabled={restartDisabled}
                  aria-label="Restart runtime sidecar"
                  className="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg border border-line-strong bg-surface-2 px-3 text-[11.5px] font-medium text-ink-2 transition-colors hover:border-line-strong hover:bg-surface-2 hover:text-ink disabled:cursor-not-allowed disabled:opacity-45 active:scale-95"
                >
                  <RotateCw
                    className={`h-3.5 w-3.5 ${runtimeRestarting ? 'animate-spin' : ''}`}
                  />
                  Restart
                </button>
              </div>

              <dl className="grid grid-cols-1 gap-px border-t border-line bg-line sm:grid-cols-4">
                <div className="min-w-0 bg-surface px-4 py-3">
                  <dt className="text-[9.5px] font-semibold uppercase tracking-[0.14em] text-ink-3">
                    Endpoint
                  </dt>
                  <dd className="mt-1 truncate text-[12.5px] text-ink">
                    {runtime?.endpoint ?? 'Not running'}
                  </dd>
                </div>
                <div className="bg-surface px-4 py-3">
                  <dt className="text-[9.5px] font-semibold uppercase tracking-[0.14em] text-ink-3">
                    Version
                  </dt>
                  <dd className="mt-1 text-[12.5px] text-ink">
                    {runtime?.version ? `v${runtime.version}` : 'Unknown'}
                  </dd>
                </div>
                <div className="bg-surface px-4 py-3">
                  <dt className="text-[9.5px] font-semibold uppercase tracking-[0.14em] text-ink-3">
                    Protocol
                  </dt>
                  <dd className="mt-1 text-[12.5px] text-ink">
                    {runtime?.protocolVersion ? `v${runtime.protocolVersion}` : 'Unknown'}
                  </dd>
                </div>
                <div className="bg-surface px-4 py-3">
                  <dt className="text-[9.5px] font-semibold uppercase tracking-[0.14em] text-ink-3">
                    Agents
                  </dt>
                  <dd className="mt-1 text-[12.5px] text-ink-2">
                    {runtime?.turnsAvailable
                      ? 'Wired'
                      : runtime
                        ? 'Unavailable'
                        : 'Unknown'}
                  </dd>
                </div>
              </dl>

              {!isMock && runtime?.status === 'ready' && (
                <div className="border-t border-line px-4 py-3.5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-[9.5px] font-semibold uppercase tracking-[0.14em] text-ink-3">
                      Agent health
                    </span>
                    {health && (
                      <span className="text-[10.5px] text-ink-3">
                        Runtime v{health.version} · protocol v{health.protocol_version} · phase{' '}
                        {health.phase}
                      </span>
                    )}
                  </div>
                  {health ? (
                    <div className="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-2">
                      {AGENT_ORDER.map((agent) => {
                        const meta = AGENTS[agent];
                        const info = health.agents[agent];
                        const ok = info.available;
                        return (
                          <div
                            key={agent}
                            className="min-w-0 rounded-xl border border-line bg-surface-2/50 px-3 py-2"
                          >
                            <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                              <span className="text-[12px] font-semibold text-ink">
                                {meta.name}
                              </span>
                              <span
                                className={`inline-flex items-center gap-1 text-[10.5px] ${
                                  ok ? 'text-ok' : 'text-danger'
                                }`}
                              >
                                <span
                                  className={`h-1.5 w-1.5 rounded-full ${
                                    ok ? 'bg-ok' : 'bg-danger'
                                  }`}
                                />
                                {ok ? 'Ready' : 'Unavailable'}
                              </span>
                              <span
                                className="ml-auto max-w-full truncate font-mono text-[10.5px] text-ink-3"
                                title={info.model ?? info.reason}
                              >
                                {info.model ?? info.reason}
                              </span>
                            </div>
                            {!ok && (info.detail || info.reason) && (
                              <p className="mt-1 break-words text-[11px] leading-snug text-danger/90">
                                {info.detail ?? info.reason}
                              </p>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  ) : healthError ? (
                    <p
                      role="alert"
                      className="mt-2 break-words text-[11.5px] leading-relaxed text-danger/90"
                    >
                      Could not read runtime health: {healthError}
                    </p>
                  ) : (
                    <p className="mt-2 text-[11.5px] text-ink-3">
                      Waiting for the runtime health report…
                    </p>
                  )}
                  {health && !health.turns_available && (
                    <p className="mt-2 text-[11.5px] leading-relaxed text-danger/90">
                      Neither agent is available. Messages will fail honestly until the runtime can
                      load them.
                    </p>
                  )}
                  {health?.warnings?.length ? (
                    <div
                      role="status"
                      className="mt-2 space-y-1 rounded-xl border border-gold/25 bg-gold/10 px-3 py-2 text-[11.5px] leading-relaxed text-ink-2"
                    >
                      {health.warnings.map((warning) => (
                        <p key={warning} className="break-words">
                          {warning}
                        </p>
                      ))}
                    </div>
                  ) : null}
                </div>
              )}

              {(runtimeError || runtime?.error) && (
                <div className="flex items-start gap-2.5 border-t border-danger/20 bg-danger/10 px-4 py-3">
                  <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-danger" />
                  <p className="min-w-0 flex-1 break-words text-[11.5px] leading-relaxed text-danger">
                    {runtimeError ?? runtime?.error}
                  </p>
                </div>
              )}
            </div>
          </section>

          {/* Voice */}
          <section aria-labelledby="settings-voice">
            <div className="mb-3 flex items-start gap-2.5">
              <Mic className="mt-0.5 h-4 w-4 shrink-0 text-ink-3" />
              <div className="min-w-0 flex-1">
                <h2
                  id="settings-voice"
                  className="font-display text-[13px] font-semibold text-ink"
                >
                  Voice
                </h2>
                <p className="mt-0.5 text-[12px] text-ink-3">
                  Private, on-device speech. Models are downloaded once and stay on this device.
                </p>
              </div>
              {!isMock && onRefreshVoice && (
                <button
                  type="button"
                  onClick={onRefreshVoice}
                  aria-label="Refresh voice status"
                  title="Refresh voice status"
                  className="grid h-8 w-8 shrink-0 place-items-center rounded-lg border border-line-strong bg-surface-2 text-ink-2 transition-colors hover:text-ink active:scale-95"
                >
                  <RotateCw className="h-3.5 w-3.5" />
                </button>
              )}
            </div>

            <div className="overflow-hidden rounded-2xl border border-line bg-surface/70">
              {isMock ? (
                <div className="flex items-start gap-3.5 px-4 py-4">
                  <span className="grid h-9 w-9 shrink-0 place-items-center rounded-xl border border-line-strong bg-surface-2 text-ink-2">
                    <Mic className="h-4 w-4" />
                  </span>
                  <div className="min-w-0 flex-1">
                    <span className="text-[13px] font-medium text-ink">Desktop app only</span>
                    <p className="mt-1.5 text-[12px] leading-relaxed text-ink-2">
                      The browser preview is a mock, so voice input and spoken replies are disabled
                      here. In the desktop app, the lightweight voice tier runs locally through the
                      bundled runtime: Moonshine tiny.en for dictation and Piper amy-low for spoken
                      replies.
                    </p>
                  </div>
                </div>
              ) : (
                <>
                  <div className="flex items-start gap-3.5 px-4 py-4">
                    <span
                      className={`grid h-9 w-9 shrink-0 place-items-center rounded-xl border ${
                        voice?.stt.available && voice?.tts.available
                          ? 'border-teal/25 bg-teal/10 text-teal'
                          : voice?.engine.available === false
                            ? 'border-danger/25 bg-danger/10 text-danger'
                            : 'border-line-strong bg-surface-2 text-ink-2'
                      }`}
                    >
                      <Volume2 className="h-4 w-4" />
                    </span>
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-[13px] font-medium text-ink">
                          Lightweight local voice
                        </span>
                        <span className="rounded-full border border-line-strong bg-surface-2 px-2 py-0.5 text-[9.5px] font-semibold uppercase tracking-[0.12em] text-ink-3">
                          {voice?.tier ?? 'lightweight'}
                        </span>
                      </div>
                      <p className="mt-1.5 text-[12px] leading-relaxed text-ink-2">
                        Engine: {voice?.engine.name ?? 'sherpa-onnx'}
                        {voice?.engine.version ? ` ${voice.engine.version}` : ''} ·{' '}
                        {voiceLoading || !voice
                          ? 'checking availability…'
                          : voice.engine.available
                            ? 'ready'
                            : `unavailable (${voice.engine.detail ?? voice.engine.reason})`}
                      </p>
                    </div>
                    {onInstallVoice && (
                      <button
                        type="button"
                        onClick={() => onInstallVoice('all')}
                        disabled={
                          voice?.install.active === true ||
                          (voice?.stt.available === true && voice?.tts.available === true)
                        }
                        className="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg border border-line-strong bg-surface-2 px-3 text-[11.5px] font-medium text-ink-2 transition-colors hover:text-ink disabled:cursor-not-allowed disabled:opacity-45 active:scale-95"
                      >
                        {voice?.install.active ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <Download className="h-3.5 w-3.5" />
                        )}
                        {voice?.install.active ? 'Installing…' : 'Install all'}
                      </button>
                    )}
                  </div>

                  <dl className="grid grid-cols-1 gap-px border-t border-line bg-line sm:grid-cols-2">
                    {(['stt', 'tts'] as const).map((component) => {
                      const info = voice?.[component];
                      const ready = info?.available === true;
                      const installed = info?.installed === true;
                      const active =
                        voice?.install.active === true &&
                        (voice.install.component === component ||
                          voice.install.component === 'all');
                      return (
                        <div key={component} className="min-w-0 bg-surface px-4 py-3">
                          <dt className="flex items-center justify-between gap-2 text-[9.5px] font-semibold uppercase tracking-[0.14em] text-ink-3">
                            <span>{component === 'stt' ? 'Speech to text' : 'Spoken replies'}</span>
                            <span
                              className={
                                voiceLoading || !voice
                                  ? 'text-ink-3'
                                  : ready
                                    ? 'text-ok'
                                    : installed
                                      ? 'text-danger'
                                      : 'text-ink-3'
                              }
                            >
                              {voiceLoading || !voice
                                ? 'Checking…'
                                : ready
                                  ? 'Ready'
                                  : installed
                                    ? 'Engine issue'
                                    : 'Not installed'}
                            </span>
                          </dt>
                          <dd className="mt-1.5 text-[12.5px] text-ink">
                            {info?.label ??
                              (component === 'stt'
                                ? 'Moonshine tiny.en (quantized)'
                                : 'Piper en_US amy-low (int8)')}
                          </dd>
                          <dd className="mt-0.5 flex flex-wrap items-center gap-2 text-[11px] text-ink-3">
                            {info?.download_bytes ? (
                              <span>{formatVoiceBytes(info.download_bytes)} download</span>
                            ) : null}
                            {!ready && !installed && onInstallVoice && (
                              <button
                                type="button"
                                onClick={() => onInstallVoice(component)}
                                disabled={voice?.install.active === true}
                                className="inline-flex items-center gap-1 rounded-md border border-line-strong bg-surface-2 px-2 py-0.5 text-[10.5px] font-medium text-ink-2 transition-colors hover:text-ink disabled:cursor-not-allowed disabled:opacity-45"
                              >
                                <Download className="h-3 w-3" />
                                Install
                              </button>
                            )}
                            {installed && !ready && info?.reason && (
                              <span className="break-words text-danger/90">{info.reason}</span>
                            )}
                          </dd>
                          {active && voice && (
                            <div className="mt-2">
                              <div className="h-1.5 overflow-hidden rounded-full bg-surface-3">
                                <div
                                  className="h-full rounded-full bg-teal transition-all duration-300"
                                  style={{ width: `${Math.max(2, voice.install.percent)}%` }}
                                />
                              </div>
                              <p className="mt-1 text-[10.5px] tabular-nums text-ink-3">
                                {voice.install.phase} · {voice.install.percent.toFixed(0)}% (
                                {formatVoiceBytes(voice.install.downloaded)} /{' '}
                                {formatVoiceBytes(voice.install.total)})
                              </p>
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </dl>

                  {voice?.install.error && (
                    <div className="flex items-start gap-2.5 border-t border-danger/20 bg-danger/10 px-4 py-3">
                      <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-danger" />
                      <p className="min-w-0 flex-1 break-words text-[11.5px] leading-relaxed text-danger">
                        Voice install failed: {voice.install.error}
                      </p>
                    </div>
                  )}
                  {voiceError && (
                    <div className="flex items-start gap-2.5 border-t border-danger/20 bg-danger/10 px-4 py-3">
                      <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-danger" />
                      <p className="min-w-0 flex-1 break-words text-[11.5px] leading-relaxed text-danger">
                        {voiceError}
                      </p>
                    </div>
                  )}

                  <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line px-4 py-3">
                    <div className="min-w-0 flex-1">
                      <p className="text-[12.5px] font-medium text-ink">
                        Read new replies aloud automatically
                      </p>
                      <p className="mt-0.5 text-[11px] text-ink-3">
                        Uses the spoken-replies model after each answer finishes. You can also press
                        the speaker on any reply.
                      </p>
                    </div>
                    <button
                      type="button"
                      role="switch"
                      aria-checked={autoRead}
                      aria-label="Read new replies aloud automatically"
                      onClick={() => onToggleAutoRead?.(!autoRead)}
                      disabled={!onToggleAutoRead}
                      className={`relative h-6 w-11 shrink-0 rounded-full border transition-colors duration-200 disabled:cursor-not-allowed disabled:opacity-50 ${
                        autoRead ? 'border-teal/50 bg-teal/30' : 'border-line-strong bg-surface-2'
                      }`}
                    >
                      <span
                        className={`absolute top-0.5 h-4 w-4 rounded-full transition-all duration-200 ${
                          autoRead ? 'left-[22px] bg-teal' : 'left-0.5 bg-ink-3'
                        }`}
                      />
                    </button>
                  </div>
                </>
              )}
            </div>
          </section>

          {/* Model & runtime */}
          {modelSettings && (
            <section aria-labelledby="settings-model">
              <div className="mb-3 flex items-start gap-2.5">
                <Cpu className="mt-0.5 h-4 w-4 shrink-0 text-ink-3" />
                <div className="min-w-0 flex-1">
                  <h2
                    id="settings-model"
                    className="font-display text-[13px] font-semibold text-ink"
                  >
                    Model &amp; runtime
                  </h2>
                  <p className="mt-0.5 text-[12px] text-ink-3">
                    Choose which installed local model answers, and which tools it may use.
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => void modelSettings.refresh()}
                  disabled={modelSettings.loading}
                  aria-label="Refresh models"
                  title="Refresh models and runtime settings"
                  className="grid h-7 w-7 shrink-0 place-items-center rounded-lg text-ink-3 transition-colors hover:bg-surface-2 hover:text-ink disabled:cursor-not-allowed disabled:opacity-45"
                >
                  <RefreshCw
                    className={`h-3.5 w-3.5 ${modelSettings.loading ? 'animate-spin' : ''}`}
                  />
                </button>
              </div>

              <div className="overflow-hidden rounded-2xl border border-line bg-surface/70">
                <ModelControls controller={modelSettings} isMock={isMock} />

                <div className="flex items-center justify-between gap-3 border-t border-line px-4 py-3">
                  <div className="min-w-0 flex-1">
                    <p className="text-[12.5px] font-medium text-ink">Allow tools</p>
                    <p className="mt-0.5 text-[11px] leading-relaxed text-ink-3">
                      Let PARTH read files, search the web, and run approved local commands.
                    </p>
                  </div>
                  <button
                    type="button"
                    role="switch"
                    aria-checked={modelSettings.settings?.tools ?? true}
                    aria-label="Allow tools"
                    onClick={() =>
                      void modelSettings.updateSettings({
                        tools: !(modelSettings.settings?.tools ?? true),
                      })
                    }
                    disabled={
                      modelSettings.busy !== null || modelSettings.settings === null
                    }
                    className={`relative h-6 w-11 shrink-0 rounded-full border transition-colors duration-200 disabled:cursor-not-allowed disabled:opacity-50 ${
                      (modelSettings.settings?.tools ?? true)
                        ? 'border-gold/50 bg-gold/30'
                        : 'border-line-strong bg-surface-2'
                    }`}
                  >
                    <span
                      className={`absolute top-0.5 h-4 w-4 rounded-full transition-all duration-200 ${
                        (modelSettings.settings?.tools ?? true)
                          ? 'left-[22px] bg-gold'
                          : 'left-0.5 bg-ink-3'
                      }`}
                    />
                  </button>
                </div>

                <div className="flex items-center justify-between gap-3 border-t border-line px-4 py-3">
                  <div className="min-w-0 flex-1">
                    <p className="text-[12.5px] font-medium text-ink">Thinking mode</p>
                    <p className="mt-0.5 text-[11px] leading-relaxed text-ink-3">
                      Ask the model to reason step by step when it supports thinking.
                    </p>
                  </div>
                  <button
                    type="button"
                    role="switch"
                    aria-checked={modelSettings.settings?.think ?? false}
                    aria-label="Enable thinking"
                    onClick={() =>
                      void modelSettings.updateSettings({
                        think: !(modelSettings.settings?.think ?? false),
                      })
                    }
                    disabled={
                      modelSettings.busy !== null || modelSettings.settings === null
                    }
                    className={`relative h-6 w-11 shrink-0 rounded-full border transition-colors duration-200 disabled:cursor-not-allowed disabled:opacity-50 ${
                      modelSettings.settings?.think
                        ? 'border-teal/50 bg-teal/30'
                        : 'border-line-strong bg-surface-2'
                    }`}
                  >
                    <span
                      className={`absolute top-0.5 h-4 w-4 rounded-full transition-all duration-200 ${
                        modelSettings.settings?.think ? 'left-[22px] bg-teal' : 'left-0.5 bg-ink-3'
                      }`}
                    />
                  </button>
                </div>

                <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line px-4 py-3">
                  <div className="min-w-0 flex-1">
                    <p className="text-[12.5px] font-medium text-ink">Unload model</p>
                    <p className="mt-0.5 text-[11px] leading-relaxed text-ink-3">
                      Free memory when you are done. The next message loads it again.
                    </p>
                  </div>
                  <button
                    type="button"
                    onClick={() => void modelSettings.unloadModel()}
                    disabled={modelSettings.busy !== null}
                    className="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg border border-line-strong bg-surface-2 px-2.5 text-[11.5px] font-medium text-ink-2 transition-colors hover:bg-surface-3 hover:text-ink disabled:cursor-not-allowed disabled:opacity-45"
                  >
                    {modelSettings.busy === 'unload' ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <Power className="h-3.5 w-3.5" />
                    )}
                    Unload model
                  </button>
                </div>

                {modelSettings.message && (
                  <div
                    role="status"
                    className="border-t border-line bg-surface-2/50 px-4 py-2.5 text-[11.5px] leading-relaxed text-ink-2"
                  >
                    {modelSettings.message}
                  </div>
                )}
                {modelSettings.error && (
                  <div className="flex items-start gap-2.5 border-t border-danger/20 bg-danger/10 px-4 py-3">
                    <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-danger" />
                    <p className="min-w-0 flex-1 break-words text-[11.5px] leading-relaxed text-danger">
                      {modelSettings.error}
                    </p>
                  </div>
                )}
              </div>
            </section>
          )}

          {/* Shortcuts */}
          <section aria-labelledby="settings-shortcuts">
            <div className="mb-3 flex items-start gap-2.5">
              <Keyboard className="mt-0.5 h-4 w-4 shrink-0 text-ink-3" />
              <div>
                <h2
                  id="settings-shortcuts"
                  className="font-display text-[13px] font-semibold text-ink"
                >
                  Keyboard shortcuts
                </h2>
                <p className="mt-0.5 text-[12px] text-ink-3">
                  Stay on the keyboard while you work.
                </p>
              </div>
            </div>

            <div className="divide-y divide-line overflow-hidden rounded-2xl border border-line bg-surface/70">
              {SHORTCUTS.map((shortcut) => (
                <div
                  key={shortcut.label}
                  className="flex items-center justify-between gap-4 px-4 py-2.5"
                >
                  <span className="text-[12.5px] text-ink-2">{shortcut.label}</span>
                  <span className="flex shrink-0 items-center gap-1.5">
                    {shortcut.keys.map((key) => (
                      <span key={key} className="kbd">
                        {key}
                      </span>
                    ))}
                  </span>
                </div>
              ))}
            </div>
          </section>

          {/* About */}
          <section aria-labelledby="settings-about">
            <div className="mb-3">
              <h2 id="settings-about" className="font-display text-[13px] font-semibold text-ink">
                About
              </h2>
              <p className="mt-0.5 text-[12px] text-ink-3">
                A standalone desktop workspace for reasoning and engineering.
              </p>
            </div>

            <div className="overflow-hidden rounded-2xl border border-line bg-surface/70">
              <div className="flex items-center gap-3.5 px-4 py-4">
                <YuktevaMark className="h-11 w-11" />
                <div>
                  <div className="flex items-center gap-2">
                    <span className="font-display text-[14px] font-semibold tracking-[0.12em] text-ink">
                      YUKTEVA
                    </span>
                    <span className="rounded-full border border-line bg-surface-2 px-2 py-0.5 text-[10px] font-medium text-ink-3">
                      v2.0.0
                    </span>
                  </div>
                  <p className="mt-0.5 text-[11.5px] text-ink-3">
                    PARTH reasons · NALA builds · One calm workspace
                  </p>
                </div>
              </div>

              <dl className="grid grid-cols-1 gap-px border-t border-line bg-line sm:grid-cols-2">
                <div className="bg-surface px-4 py-3">
                  <dt className="text-[9.5px] font-semibold uppercase tracking-[0.14em] text-ink-3">
                    Stack
                  </dt>
                  <dd className="mt-1 text-[12.5px] text-ink">
                    Tauri 2 · Rust · React 19 · Python runtime
                  </dd>
                </div>
                <div className="bg-surface px-4 py-3">
                  <dt className="text-[9.5px] font-semibold uppercase tracking-[0.14em] text-ink-3">
                    Runtime
                  </dt>
                  <dd className="mt-1 text-[12.5px] text-ink">{transportLabel}</dd>
                </div>
                <div className="bg-surface px-4 py-3">
                  <dt className="text-[9.5px] font-semibold uppercase tracking-[0.14em] text-ink-3">
                    Data
                  </dt>
                  <dd className="mt-1 text-[12.5px] text-ink">
                    {isMock
                      ? 'In-page preview state only'
                      : 'Local only — conversations stay on this device'}
                  </dd>
                </div>
                <div className="bg-surface px-4 py-3">
                  <dt className="text-[9.5px] font-semibold uppercase tracking-[0.14em] text-ink-3">
                    Agents
                  </dt>
                  <dd className="mt-1 text-[12.5px] text-ink">PARTH · NALA</dd>
                </div>
              </dl>
            </div>
          </section>
        </div>
      </div>
    </main>
  );
}

function ModelControls({
  controller,
  isMock,
}: {
  controller: RuntimeSettingsController;
  isMock: boolean;
}) {
  const models = controller.models?.models ?? [];
  const current = controller.models?.current ?? controller.settings?.model ?? null;
  const [selected, setSelected] = useState(current ?? '');

  useEffect(() => {
    if (current) setSelected(current);
  }, [current]);

  const names = models.map((model) => model.name);
  const options = current && !names.includes(current) ? [current, ...names] : names;
  const chosen = models.find((model) => model.name === selected) ?? null;
  const applyDisabled =
    controller.busy !== null ||
    controller.loading ||
    !selected ||
    models.length === 0 ||
    selected === current;

  return (
    <div className="px-4 py-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">
          <p className="text-[12.5px] font-medium text-ink">Active PARTH model</p>
          <p className="mt-0.5 break-words text-[11px] text-ink-3">
            {isMock
              ? 'Browser preview mock — the model list is simulated.'
              : current
                ? `Currently answering with ${current}.`
                : 'No model is selected yet.'}
          </p>
        </div>
        {chosen && (
          <span className="shrink-0 rounded-full border border-line bg-surface-2 px-2 py-0.5 text-[10.5px] text-ink-3">
            {[
              chosen.params,
              chosen.family,
              chosen.size > 0 ? formatVoiceBytes(chosen.size) : '',
            ]
              .filter(Boolean)
              .join(' · ')}
          </span>
        )}
      </div>

      {controller.loading && controller.models === null ? (
        <p className="mt-3 flex items-center gap-2 text-[11.5px] text-ink-3">
          <Loader2 className="h-3.5 w-3.5 animate-spin" /> Reading installed models…
        </p>
      ) : models.length === 0 ? (
        <p className="mt-3 rounded-lg border border-dashed border-line-strong/70 px-3 py-2 text-[11.5px] leading-relaxed text-ink-3">
          {isMock
            ? 'Model switching is only available in the desktop app with the local runtime.'
            : 'No installed Ollama models were reported. Start Ollama and install a model, then refresh.'}
        </p>
      ) : (
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <select
            value={selected}
            onChange={(event) => setSelected(event.target.value)}
            aria-label="Active PARTH model"
            disabled={controller.busy !== null}
            className="h-9 min-w-0 flex-1 rounded-lg border border-line bg-bg/50 px-2.5 text-[12px] text-ink outline-none focus:border-line-strong disabled:opacity-50"
          >
            {!selected && <option value="">Choose a model…</option>}
            {options.map((name) => (
              <option key={name} value={name}>
                {name}
                {name === current ? ' (current)' : ''}
              </option>
            ))}
          </select>
          <button
            type="button"
            onClick={() => void controller.selectModel(selected)}
            disabled={applyDisabled}
            className="inline-flex h-9 shrink-0 items-center gap-1.5 rounded-lg border border-gold/35 bg-gold/10 px-3 text-[12px] font-medium text-gold transition-colors hover:bg-gold/15 disabled:cursor-not-allowed disabled:opacity-45"
          >
            {controller.busy === 'model' && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
            Use model
          </button>
        </div>
      )}
    </div>
  );
}

function ThemeTile({
  name,
  hint,
  selected,
  onSelect,
  variant,
}: {
  name: string;
  hint: string;
  selected: boolean;
  onSelect: () => void;
  variant: Theme;
}) {
  const isDark = variant === 'dark';

  return (
    <button
      type="button"
      onClick={onSelect}
      aria-pressed={selected}
      className={`group rounded-xl border p-2 text-left transition-all duration-200 active:scale-[0.99] ${
        selected
          ? 'border-gold/50 bg-surface-2/80'
          : 'border-line bg-surface/50 hover:border-line-strong hover:bg-surface-2/40'
      }`}
    >
      <div
        className={`relative h-[76px] overflow-hidden rounded-lg border ${
          isDark ? 'border-[#22222b] bg-[#0d0d10]' : 'border-[#e4ded2] bg-[#f6f3ec]'
        }`}
      >
        <div
          className={`absolute inset-y-0 left-0 w-[30px] border-r ${
            isDark ? 'border-[#22222b] bg-[#131317]' : 'border-[#e4ded2] bg-[#fbf9f5]'
          }`}
        />
        <div
          className={`absolute left-[42px] right-3 top-3 h-2 rounded-full ${
            isDark ? 'bg-[#2a2a33]' : 'bg-[#d6cfc2]'
          }`}
        />
        <div
          className={`absolute left-[42px] top-7 h-1.5 w-12 rounded-full ${
            isDark ? 'bg-[#e2a355]' : 'bg-[#a8631a]'
          }`}
        />
        <div
          className={`absolute left-[42px] right-3 top-10 h-6 rounded-md border ${
            isDark ? 'border-[#22222b] bg-[#19191f]' : 'border-[#e4ded2] bg-[#ffffff]'
          }`}
        />
        <div
          className={`absolute bottom-2 left-[42px] h-3 w-16 rounded-md ${
            isDark ? 'bg-[#58b8b1]' : 'bg-[#17756f]'
          }`}
        />
      </div>

      <div className="mt-2 flex items-center justify-between gap-2 px-1">
        <div className="min-w-0">
          <div className="truncate text-[12px] font-medium text-ink">{name}</div>
          <div className="truncate text-[10.5px] text-ink-3">{hint}</div>
        </div>
        {selected && (
          <span className="grid h-5 w-5 shrink-0 place-items-center rounded-full bg-gold text-bg">
            <Check className="h-3 w-3" strokeWidth={3} />
          </span>
        )}
      </div>
    </button>
  );
}
