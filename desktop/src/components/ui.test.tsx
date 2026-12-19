import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { NavRail } from './NavRail';
import { Composer } from './Composer';
import { MessageItem } from './MessageItem';
import { SettingsView } from './SettingsView';
import type { RuntimeHealth } from '../lib/backend';
import type { RuntimeStatus } from '../lib/runtime';

afterEach(cleanup);

describe('NavRail', () => {
  it('reflects the active agent and emits navigation intents', () => {
    const onSelectAgent = vi.fn();
    const onToggleSettings = vi.fn();
    const onToggleTheme = vi.fn();

    render(
      <NavRail
        activeAgent="parth"
        onSelectAgent={onSelectAgent}
        section="chat"
        onToggleSettings={onToggleSettings}
        theme="dark"
        onToggleTheme={onToggleTheme}
      />,
    );

    const parth = screen.getByRole('button', { name: /Switch to PARTH/ });
    const nala = screen.getByRole('button', { name: /Switch to NALA/ });
    expect(parth.getAttribute('aria-pressed')).toBe('true');
    expect(nala.getAttribute('aria-pressed')).toBe('false');

    fireEvent.click(nala);
    expect(onSelectAgent).toHaveBeenCalledWith('nala');

    fireEvent.click(screen.getByRole('button', { name: /Ivory light theme/i }));
    expect(onToggleTheme).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('button', { name: /Open settings/i }));
    expect(onToggleSettings).toHaveBeenCalledTimes(1);
  });
});

describe('MessageItem', () => {
  it('renders partial reply text and the error detail distinctly', () => {
    render(
      <MessageItem
        agent="parth"
        message={{
          id: 'a-1',
          role: 'assistant',
          content: 'Partial answer before the failure.',
          status: 'error',
          error: 'Connection lost',
          attachments: [],
          created_at: 100,
          toolCalls: [],
          approvals: [],
          statusText: null,
        }}
      />,
    );
    expect(screen.getByText('Partial answer before the failure.')).toBeTruthy();
    expect(screen.getByRole('alert').textContent).toContain('Connection lost');
  });
});

describe('Composer', () => {
  it('sends trimmed text on Enter and keeps Shift+Enter for new lines', async () => {
    const onSend = vi.fn().mockResolvedValue(undefined);
    render(<Composer agent="parth" isStreaming={false} onSend={onSend} />);

    const input = screen.getByRole('textbox') as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: '  hello parth  ' } });

    fireEvent.keyDown(input, { key: 'Enter', shiftKey: true });
    expect(onSend).not.toHaveBeenCalled();

    fireEvent.keyDown(input, { key: 'Enter' });
    expect(onSend).toHaveBeenCalledWith('hello parth');
    await vi.waitFor(() => expect(input.value).toBe(''));
  });

  it('does not send while a reply is streaming', () => {
    const onSend = vi.fn();
    const onStop = vi.fn();
    render(<Composer agent="nala" isStreaming onSend={onSend} onStop={onStop} />);

    const input = screen.getByRole('textbox') as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: 'blocked while streaming' } });
    fireEvent.keyDown(input, { key: 'Enter' });

    expect(onSend).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: /Send message/i })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /Stop reply/i }));
    expect(onStop).toHaveBeenCalledTimes(1);
    expect(screen.getByText(/NALA is replying/i)).toBeTruthy();
  });
});

function readyRuntime(overrides: Partial<RuntimeStatus> = {}): RuntimeStatus {
  return {
    status: 'ready',
    endpoint: 'http://127.0.0.1:51234',
    port: 51234,
    pid: 4242,
    version: '0.4.0',
    protocolVersion: 1,
    phase: 4,
    mock: false,
    turnsAvailable: true,
    restartCount: 0,
    error: null,
    ...overrides,
  };
}

function readyHealth(overrides: Partial<RuntimeHealth> = {}): RuntimeHealth {
  return {
    status: 'ok',
    version: '0.4.0',
    protocol_version: 1,
    phase: 4,
    mock: false,
    turns_available: true,
    agents: {
      parth: { available: true, reason: 'ready', model: 'qwen3.5-9b-text' },
      nala: { available: true, reason: 'ready', model: 'ornith-1.5-9b-text' },
    },
    ...overrides,
  };
}

describe('SettingsView runtime sidecar', () => {
  it('shows the wired sidecar and per-agent runtime health', () => {
    const onRestartRuntime = vi.fn();
    render(
      <SettingsView
        theme="dark"
        onThemeChange={() => {}}
        activeAgent="parth"
        onSelectAgent={() => {}}
        connectionStatus="ready"
        connectionError={null}
        onRetryConnection={() => {}}
        onBack={() => {}}
        transportLabel="Local runtime bridge"
        isMock={false}
        health={readyHealth()}
        runtime={readyRuntime()}
        runtimeError={null}
        runtimeRestarting={false}
        runtimeSupported
        onRestartRuntime={onRestartRuntime}
      />,
    );

    expect(screen.getByText('Runtime sidecar')).toBeTruthy();
    expect(screen.getByText('http://127.0.0.1:51234')).toBeTruthy();
    expect(screen.getByText('v0.4.0')).toBeTruthy();
    expect(screen.getByText('Wired')).toBeTruthy();
    expect(screen.getByText('Runtime v0.4.0 · protocol v1 · phase 4')).toBeTruthy();
    expect(screen.getAllByText('qwen3.5-9b-text').length).toBeGreaterThan(0);
    expect(screen.getAllByText('ornith-1.5-9b-text').length).toBeGreaterThan(0);

    fireEvent.click(screen.getByRole('button', { name: /Restart runtime sidecar/i }));
    expect(onRestartRuntime).toHaveBeenCalledTimes(1);
  });

  it('shows why an agent is unavailable without presenting a mock reply', () => {
    render(
      <SettingsView
        theme="dark"
        onThemeChange={() => {}}
        activeAgent="parth"
        onSelectAgent={() => {}}
        connectionStatus="ready"
        connectionError={null}
        onRetryConnection={() => {}}
        onBack={() => {}}
        transportLabel="Local runtime bridge"
        isMock={false}
        health={readyHealth({
          turns_available: false,
          agents: {
            parth: {
              available: false,
              reason: 'import_failed',
              detail: 'PARTH import failed: missing model helper',
            },
            nala: { available: true, reason: 'ready', model: 'ornith-1.5-9b-text' },
          },
        })}
        runtime={readyRuntime({ turnsAvailable: false })}
        runtimeError={null}
        runtimeRestarting={false}
        runtimeSupported
        onRestartRuntime={() => {}}
      />,
    );

    expect(screen.getByText('PARTH import failed: missing model helper')).toBeTruthy();
    expect(screen.getByText(/Neither agent is available/i)).toBeTruthy();
  });

  it('surfaces a runtime health query failure honestly', () => {
    render(
      <SettingsView
        theme="dark"
        onThemeChange={() => {}}
        activeAgent="parth"
        onSelectAgent={() => {}}
        connectionStatus="ready"
        connectionError={null}
        onRetryConnection={() => {}}
        onBack={() => {}}
        transportLabel="Local runtime bridge"
        isMock={false}
        health={null}
        healthError="runtime_unavailable: runtime is restarting"
        runtime={readyRuntime()}
        runtimeError={null}
        runtimeRestarting={false}
        runtimeSupported
        onRestartRuntime={() => {}}
      />,
    );

    expect(screen.getByRole('alert').textContent).toContain(
      'Could not read runtime health: runtime_unavailable: runtime is restarting',
    );
  });

  it('surfaces a supervisor error with a restart action', () => {
    render(
      <SettingsView
        theme="dark"
        onThemeChange={() => {}}
        activeAgent="parth"
        onSelectAgent={() => {}}
        connectionStatus="ready"
        connectionError={null}
        onRetryConnection={() => {}}
        onBack={() => {}}
        transportLabel="Tauri command bridge"
        runtime={readyRuntime({
          status: 'error',
          endpoint: null,
          port: null,
          pid: null,
          error: 'Runtime failed 3 consecutive health checks.',
        })}
        runtimeError={null}
        runtimeRestarting={false}
        runtimeSupported
        onRestartRuntime={() => {}}
      />,
    );

    expect(screen.getByText('Runtime failed 3 consecutive health checks.')).toBeTruthy();
    const restart = screen.getByRole('button', { name: /Restart runtime sidecar/i });
    expect((restart as HTMLButtonElement).disabled).toBe(false);
  });
});
