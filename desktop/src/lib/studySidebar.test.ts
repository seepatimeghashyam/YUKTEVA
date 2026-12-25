import { beforeEach, describe, expect, it } from 'vitest';
import {
  readStudySidebarCollapsed,
  storeStudySidebarCollapsed,
  STUDY_SIDEBAR_STORAGE_KEY,
} from './studySidebar';

describe('study sidebar persistence', () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  it('defaults to expanded', () => {
    expect(readStudySidebarCollapsed()).toBe(false);
  });

  it('persists collapsed and expanded states', () => {
    storeStudySidebarCollapsed(true);
    expect(window.localStorage.getItem(STUDY_SIDEBAR_STORAGE_KEY)).toBe('1');
    expect(readStudySidebarCollapsed()).toBe(true);

    storeStudySidebarCollapsed(false);
    expect(window.localStorage.getItem(STUDY_SIDEBAR_STORAGE_KEY)).toBe('0');
    expect(readStudySidebarCollapsed()).toBe(false);
  });

  it('treats unknown stored values as expanded', () => {
    window.localStorage.setItem(STUDY_SIDEBAR_STORAGE_KEY, 'maybe');
    expect(readStudySidebarCollapsed()).toBe(false);
  });
});
