import { beforeEach, describe, expect, it } from 'vitest';
import { readStoredTheme, THEME_STORAGE_KEY } from './theme';

describe('readStoredTheme', () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  it('defaults to Obsidian dark', () => {
    expect(readStoredTheme()).toBe('dark');
  });

  it('reads a stored light or dark preference', () => {
    window.localStorage.setItem(THEME_STORAGE_KEY, 'light');
    expect(readStoredTheme()).toBe('light');
    window.localStorage.setItem(THEME_STORAGE_KEY, 'dark');
    expect(readStoredTheme()).toBe('dark');
  });

  it('ignores unknown stored values', () => {
    window.localStorage.setItem(THEME_STORAGE_KEY, 'neon');
    expect(readStoredTheme()).toBe('dark');
  });
});
