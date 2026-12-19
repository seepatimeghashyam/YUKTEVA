import { renderHook, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import {
  RUNTIME_STATE_LABELS,
  runtimeBridge,
  useRuntimeHealth,
  useRuntimeStatus,
} from './runtime';

describe('runtime bridge (browser preview)', () => {
  it('is honest that the sidecar only exists in the desktop app', async () => {
    expect(runtimeBridge.supported).toBe(false);
    await expect(runtimeBridge.getStatus()).rejects.toThrow(/packaged desktop app/i);
    await expect(runtimeBridge.restart()).rejects.toThrow(/packaged desktop app/i);
    const unlisten = await runtimeBridge.onStatus(() => {});
    expect(typeof unlisten).toBe('function');
    unlisten();
  });

  it('reports no status or false error in browser preview', async () => {
    const { result } = renderHook(() => useRuntimeStatus());
    await waitFor(() => expect(result.current.supported).toBe(false));
    expect(result.current.status).toBeNull();
    expect(result.current.error).toBeNull();
    expect(result.current.restarting).toBe(false);
  });

  it('reports clearly labeled mock health in browser preview', async () => {
    const { result } = renderHook(() => useRuntimeHealth(null));
    await waitFor(() => expect(result.current.health).not.toBeNull());
    expect(result.current.error).toBeNull();
    expect(result.current.health).toMatchObject({
      mock: true,
      turns_available: true,
      version: 'browser-preview',
    });
    expect(result.current.health?.agents.parth.model).toMatch(/simulated/i);
    expect(result.current.health?.agents.nala.available).toBe(true);
  });

  it('has labels for every supervisor state', () => {
    expect(RUNTIME_STATE_LABELS).toMatchObject({
      starting: 'Starting',
      ready: 'Ready',
      restarting: 'Restarting',
      error: 'Error',
      stopped: 'Stopped',
    });
  });
});
