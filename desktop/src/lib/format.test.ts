import { describe, expect, it } from 'vitest';
import {
  conversationPreview,
  deriveTitle,
  formatTokenCount,
  relativeTime,
  toErrorMessage,
} from './format';
import type { Conversation } from './backend';

describe('relativeTime', () => {
  const now = 1_800_000_000_000;

  it('formats recent timestamps', () => {
    expect(relativeTime(now / 1000 - 10, now)).toBe('now');
    expect(relativeTime(now / 1000 - 5 * 60, now)).toBe('5m');
    expect(relativeTime(now / 1000 - 2 * 3600, now)).toBe('2h');
    expect(relativeTime(now / 1000 - 86_400, now)).toBe('Yesterday');
    expect(relativeTime(now / 1000 - 3 * 86_400, now)).toBe('3d');
  });

  it('clamps future timestamps to now', () => {
    expect(relativeTime(now / 1000 + 500, now)).toBe('now');
  });
});

describe('deriveTitle', () => {
  it('uses the first non-empty line', () => {
    expect(deriveTitle('\n\n  Refactor the runtime  \nmore detail')).toBe(
      'Refactor the runtime',
    );
  });

  it('truncates long titles to 48 characters with an ellipsis', () => {
    const long = 'a'.repeat(80);
    expect(deriveTitle(long)).toBe(`${'a'.repeat(48)}…`);
  });

  it('falls back to a default title for blank input', () => {
    expect(deriveTitle('   \n ')).toBe('New conversation');
  });
});

describe('conversationPreview', () => {
  const base: Conversation = {
    id: 'c',
    title: 'T',
    agent: 'parth',
    created_at: 0,
    updated_at: 0,
    messages: [],
  };

  it('reports empty conversations', () => {
    expect(conversationPreview(base)).toBe('No messages yet');
  });

  it('strips markdown noise from the last message', () => {
    const preview = conversationPreview({
      ...base,
      messages: [
        {
          id: 'm',
          role: 'assistant',
          status: 'done',
          attachments: [],
          created_at: 0,
          content: '## Heading\n\n- **Bold** item with `code`\n\n```ts\nconst x = 1;\n```',
        },
      ],
    });
    expect(preview).not.toContain('#');
    expect(preview).not.toContain('```');
    expect(preview).not.toContain('**');
    expect(preview).toContain('Heading');
    expect(preview).toContain('Bold item with code');
  });
});

describe('formatTokenCount', () => {
  it('formats compact token counts', () => {
    expect(formatTokenCount(0)).toBe('0');
    expect(formatTokenCount(999)).toBe('999');
    expect(formatTokenCount(1000)).toBe('1k');
    expect(formatTokenCount(6200)).toBe('6.2k');
    expect(formatTokenCount(32768)).toBe('32.8k');
    expect(formatTokenCount(123_456)).toBe('123k');
    expect(formatTokenCount(1_250_000)).toBe('1.3M');
    expect(formatTokenCount(Number.NaN)).toBe('0');
  });
});

describe('toErrorMessage', () => {
  it('normalizes common error shapes', () => {
    expect(toErrorMessage('plain')).toBe('plain');
    expect(toErrorMessage(new Error('boom'))).toBe('boom');
    expect(toErrorMessage({ message: 'object' })).toBe('object');
    expect(toErrorMessage(42)).toBe('Unknown error');
  });
});
