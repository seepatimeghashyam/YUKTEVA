export type Theme = 'dark' | 'light';

export const THEME_STORAGE_KEY = 'yukteva.theme';

/**
 * Keep the native window chrome (title bar, resize borders) in step with the
 * in-app theme. No-op in a plain browser preview.
 */
export function syncNativeWindowTheme(theme: Theme): void {
  if (typeof window === 'undefined') return;
  const isTauri = '__TAURI_INTERNALS__' in window || '__TAURI__' in window;
  if (!isTauri) return;

  void import('@tauri-apps/api/window')
    .then(({ getCurrentWindow }) => getCurrentWindow().setTheme(theme))
    .catch(() => {
      // Older WebView2 builds may ignore the theme request; the UI still updates.
    });
}

export function readStoredTheme(): Theme {
  try {
    const stored = window.localStorage.getItem(THEME_STORAGE_KEY);
    if (stored === 'light' || stored === 'dark') return stored;
  } catch {
    // localStorage may be unavailable; fall back to the default theme.
  }
  return 'dark';
}
