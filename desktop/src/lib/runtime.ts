import { invoke } from '@tauri-apps/api/core';
import { listen } from '@tauri-apps/api/event';
import { useCallback, useEffect, useRef, useState } from 'react';
import { backend, type RuntimeHealth } from './backend';
import { toErrorMessage } from './format';

export type RuntimeState = 'starting' | 'ready' | 'restarting' | 'error' | 'stopped';

/** Snapshot emitted by the Rust supervisor (`runtime_process.rs`). */
export interface RuntimeStatus {
  status: RuntimeState;
  endpoint: string | null;
  port: number | null;
  pid: number | null;
  version: string | null;
  protocolVersion: number | null;
  phase: number | null;
  mock: boolean | null;
  turnsAvailable: boolean | null;
  restartCount: number;
  error: string | null;
}

export interface RuntimeBridge {
  readonly supported: boolean;
  getStatus(): Promise<RuntimeStatus>;
  restart(): Promise<void>;
  onStatus(handler: (status: RuntimeStatus) => void): Promise<() => void>;
}

function isTauriRuntime(): boolean {
  return (
    typeof window !== 'undefined' &&
    ('__TAURI_INTERNALS__' in window || '__TAURI__' in window)
  );
}

const browserRuntimeBridge: RuntimeBridge = {
  supported: false,
  async getStatus() {
    throw new Error('The runtime sidecar is only available in the packaged desktop app.');
  },
  async restart() {
    throw new Error('The runtime sidecar is only available in the packaged desktop app.');
  },
  async onStatus() {
    return () => {};
  },
};

function createTauriRuntimeBridge(): RuntimeBridge {
  return {
    supported: true,
    async getStatus() {
      return invoke<RuntimeStatus>('runtime_status');
    },
    async restart() {
      await invoke('runtime_restart');
    },
    async onStatus(handler) {
      return listen<RuntimeStatus>('runtime-status', (event) => handler(event.payload));
    },
  };
}

export const runtimeBridge: RuntimeBridge = isTauriRuntime()
  ? createTauriRuntimeBridge()
  : browserRuntimeBridge;

export interface UseRuntimeStatusResult {
  status: RuntimeStatus | null;
  error: string | null;
  restarting: boolean;
  supported: boolean;
  restart: () => Promise<void>;
}

/** Reads the sidecar snapshot and follows `runtime-status` events. */
export function useRuntimeStatus(): UseRuntimeStatusResult {
  const [status, setStatus] = useState<RuntimeStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [restarting, setRestarting] = useState(false);

  useEffect(() => {
    if (!runtimeBridge.supported) return;
    let disposed = false;
    let received = false;
    let off: (() => void) | undefined;

    const connect = async () => {
      try {
        const unlisten = await runtimeBridge.onStatus((next) => {
          if (disposed) return;
          received = true;
          setStatus(next);
          setError(null);
        });
        if (disposed) {
          unlisten();
          return;
        }
        off = unlisten;
        if (!received) {
          const initial = await runtimeBridge.getStatus();
          if (!disposed && !received) {
            setStatus(initial);
            setError(null);
          }
        }
      } catch (cause) {
        if (!disposed) setError(toErrorMessage(cause));
      }
    };

    void connect();
    return () => {
      disposed = true;
      off?.();
    };
  }, []);

  const restart = useCallback(async () => {
    setError(null);
    setRestarting(true);
    try {
      await runtimeBridge.restart();
    } catch (cause) {
      setError(toErrorMessage(cause));
    } finally {
      setRestarting(false);
    }
  }, []);

  return {
    status,
    error,
    restarting,
    supported: runtimeBridge.supported,
    restart,
  };
}

export interface UseRuntimeHealthResult {
  health: RuntimeHealth | null;
  error: string | null;
  refresh: () => Promise<void>;
}

/**
 * Reads `/health` through the active backend adapter. In the desktop app it
 * waits until the supervised sidecar is ready and refreshes whenever the
 * supervisor reports a new runtime instance; in the browser preview it reads
 * the mock health report so the UI stays honestly labeled.
 */
export function useRuntimeHealth(runtimeStatus: RuntimeStatus | null): UseRuntimeHealthResult {
  const [health, setHealth] = useState<RuntimeHealth | null>(null);
  const [error, setError] = useState<string | null>(null);
  const requestIdRef = useRef(0);

  const enabled = !runtimeBridge.supported || runtimeStatus?.status === 'ready';
  const readyKey =
    runtimeBridge.supported && runtimeStatus?.status === 'ready'
      ? `${runtimeStatus.endpoint ?? ''}:${runtimeStatus.pid ?? ''}:${runtimeStatus.restartCount}`
      : null;

  const refresh = useCallback(async () => {
    const requestId = ++requestIdRef.current;
    try {
      const next = await backend.health();
      if (requestIdRef.current !== requestId) return;
      setHealth(next);
      setError(null);
    } catch (cause) {
      if (requestIdRef.current !== requestId) return;
      setError(toErrorMessage(cause));
    }
  }, []);

  useEffect(() => {
    if (!enabled) {
      requestIdRef.current += 1;
      setHealth(null);
      setError(null);
      return;
    }
    void refresh();
  }, [enabled, readyKey, refresh]);

  return { health, error, refresh };
}

export const RUNTIME_STATE_LABELS: Record<RuntimeState, string> = {
  starting: 'Starting',
  ready: 'Ready',
  restarting: 'Restarting',
  error: 'Error',
  stopped: 'Stopped',
};
