export const STUDY_SIDEBAR_STORAGE_KEY = 'yukteva.study.sidebar.collapsed';

export function readStudySidebarCollapsed(): boolean {
  try {
    return window.localStorage.getItem(STUDY_SIDEBAR_STORAGE_KEY) === '1';
  } catch {
    // localStorage may be unavailable; keep the sidebar open for this session.
    return false;
  }
}

export function storeStudySidebarCollapsed(collapsed: boolean): void {
  try {
    window.localStorage.setItem(STUDY_SIDEBAR_STORAGE_KEY, collapsed ? '1' : '0');
  } catch {
    // Ignore storage failures; the sidebar still toggles for this session.
  }
}
