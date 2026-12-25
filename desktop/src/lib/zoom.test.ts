import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const { setZoom } = vi.hoisted(() => ({
  setZoom: vi.fn(() => Promise.resolve()),
}));

vi.mock('@tauri-apps/api/webview', () => ({
  getCurrentWebview: () => ({ setZoom }),
}));

import {
  applyZoom,
  clampZoom,
  DEFAULT_ZOOM,
  MAX_ZOOM,
  MIN_ZOOM,
  nextZoom,
  readStoredZoom,
  storeZoom,
  ZOOM_STORAGE_KEY,
  zoomActionForKey,
} from './zoom';

function keyEvent(
  key: string,
  modifiers: Partial<Pick<KeyboardEvent, 'ctrlKey' | 'metaKey' | 'altKey'>> = {},
) {
  return { key, ctrlKey: false, metaKey: false, altKey: false, ...modifiers };
}

describe('zoom shortcuts', () => {
  it('maps Ctrl + / - / 0 (and = fallback) to zoom actions', () => {
    expect(zoomActionForKey(keyEvent('+', { ctrlKey: true }))).toBe('in');
    expect(zoomActionForKey(keyEvent('=', { ctrlKey: true }))).toBe('in');
    expect(zoomActionForKey(keyEvent('-', { ctrlKey: true }))).toBe('out');
    expect(zoomActionForKey(keyEvent('_', { ctrlKey: true }))).toBe('out');
    expect(zoomActionForKey(keyEvent('0', { ctrlKey: true }))).toBe('reset');
    expect(zoomActionForKey(keyEvent('+', { metaKey: true }))).toBe('in');
  });

  it('ignores unmodified, alt, and unrelated shortcuts', () => {
    expect(zoomActionForKey(keyEvent('+'))).toBeNull();
    expect(zoomActionForKey(keyEvent('+', { ctrlKey: true, altKey: true }))).toBeNull();
    expect(zoomActionForKey(keyEvent('b', { ctrlKey: true }))).toBeNull();
  });
});

describe('zoom scale and persistence', () => {
  beforeEach(() => {
    window.localStorage.clear();
    document.documentElement.style.removeProperty('zoom');
    delete (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__;
    setZoom.mockClear();
  });

  afterEach(() => {
    delete (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__;
  });

  it('steps the scale and clamps at the limits', () => {
    expect(nextZoom(1, 'in')).toBe(1.1);
    expect(nextZoom(1.1, 'in')).toBe(1.2);
    expect(nextZoom(1, 'out')).toBe(0.9);
    expect(nextZoom(MAX_ZOOM, 'in')).toBe(MAX_ZOOM);
    expect(nextZoom(MIN_ZOOM, 'out')).toBe(MIN_ZOOM);
    expect(nextZoom(1.4, 'reset')).toBe(DEFAULT_ZOOM);
    expect(clampZoom(99)).toBe(MAX_ZOOM);
    expect(clampZoom(0.01)).toBe(MIN_ZOOM);
    expect(clampZoom(Number.NaN)).toBe(DEFAULT_ZOOM);
  });

  it('persists and restores a clamped scale', () => {
    storeZoom(1.3);
    expect(window.localStorage.getItem(ZOOM_STORAGE_KEY)).toBe('1.3');
    expect(readStoredZoom()).toBe(1.3);

    window.localStorage.setItem(ZOOM_STORAGE_KEY, '9');
    expect(readStoredZoom()).toBe(MAX_ZOOM);

    window.localStorage.setItem(ZOOM_STORAGE_KEY, 'not-a-number');
    expect(readStoredZoom()).toBe(DEFAULT_ZOOM);
  });

  it('uses CSS zoom only in the browser preview fallback', () => {
    applyZoom(1.2);
    expect(document.documentElement.style.getPropertyValue('zoom')).toBe('1.2');
    applyZoom(99);
    expect(document.documentElement.style.getPropertyValue('zoom')).toBe(String(MAX_ZOOM));
  });

  it('uses native WebView zoom in the desktop app without CSS root zoom', () => {
    document.documentElement.style.setProperty('zoom', '0.8');
    (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {};
    applyZoom(1.3);
    expect(setZoom).toHaveBeenLastCalledWith(1.3);
    expect(document.documentElement.style.getPropertyValue('zoom')).toBe('');
    applyZoom(99);
    expect(setZoom).toHaveBeenLastCalledWith(MAX_ZOOM);
    applyZoom(0.1);
    expect(setZoom).toHaveBeenLastCalledWith(MIN_ZOOM);
  });
});
