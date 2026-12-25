import { getCurrentWebview } from '@tauri-apps/api/webview';

export const ZOOM_STORAGE_KEY = 'yukteva.zoom';
export const DEFAULT_ZOOM = 1;
export const MIN_ZOOM = 0.8;
export const MAX_ZOOM = 1.6;
export const ZOOM_STEP = 0.1;

export type ZoomAction = 'in' | 'out' | 'reset';

export function clampZoom(value: number): number {
  if (!Number.isFinite(value)) return DEFAULT_ZOOM;
  const clamped = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, value));
  return Math.round(clamped * 100) / 100;
}

/** Map a keyboard event to a zoom action, or null when it is not a zoom shortcut. */
export function zoomActionForKey(
  event: Pick<KeyboardEvent, 'key' | 'ctrlKey' | 'metaKey' | 'altKey'>,
): ZoomAction | null {
  if (!(event.ctrlKey || event.metaKey) || event.altKey) return null;
  if (event.key === '+' || event.key === '=') return 'in';
  if (event.key === '-' || event.key === '_') return 'out';
  if (event.key === '0') return 'reset';
  return null;
}

export function nextZoom(current: number, action: ZoomAction): number {
  const base = clampZoom(current);
  if (action === 'reset') return DEFAULT_ZOOM;
  if (action === 'in') return clampZoom(base + ZOOM_STEP);
  return clampZoom(base - ZOOM_STEP);
}

export function readStoredZoom(): number {
  try {
    const raw = window.localStorage.getItem(ZOOM_STORAGE_KEY);
    if (raw !== null) {
      const parsed = Number(raw);
      if (Number.isFinite(parsed)) return clampZoom(parsed);
    }
  } catch {
    // localStorage may be unavailable; use the default scale.
  }
  return DEFAULT_ZOOM;
}

export function storeZoom(scale: number): void {
  try {
    window.localStorage.setItem(ZOOM_STORAGE_KEY, String(clampZoom(scale)));
  } catch {
    // Ignore storage failures; the zoom still applies for this session.
  }
}

export function applyZoom(scale: number): void {
  if (typeof document === 'undefined') return;
  const clamped = clampZoom(scale);
  const isTauri =
    typeof window !== 'undefined' &&
    ('__TAURI_INTERNALS__' in window || '__TAURI__' in window);
  if (isTauri) {
    // Scale the real WebView zoom level so the layout viewport (and background)
    // always fills the window. CSS zoom on the document root shrinks the page
    // inside the viewport and leaves blank gutters at the edges.
    document.documentElement.style.removeProperty('zoom');
    try {
      void getCurrentWebview().setZoom(clamped).catch(() => {
        // Older WebView2 builds may reject zoom requests; keep current scale.
      });
    } catch {
      // Ignore an unavailable webview bridge; keyboard zoom stays stored.
    }
    return;
  }
  // Browser preview fallback only.
  document.documentElement.style.setProperty('zoom', String(clamped));
}
