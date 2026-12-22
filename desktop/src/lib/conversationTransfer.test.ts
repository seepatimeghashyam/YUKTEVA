import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  conversationExportFileName,
  downloadConversationBundle,
  parseConversationBundle,
} from './conversationTransfer';
import type { ConversationExportBundle } from './backend';

describe('conversation export/import helpers', () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  it('names export files with the current date', () => {
    expect(conversationExportFileName(new Date('2026-12-22T10:00:00Z'))).toBe(
      'yukteva-conversations-2026-12-22.json',
    );
  });

  it('parses a minimal valid bundle and defaults the version', () => {
    const bundle = parseConversationBundle(
      JSON.stringify({
        conversations: [{ agent: 'parth', title: 'Imported', messages: [] }],
      }),
    );
    expect(bundle.version).toBe(1);
    expect(bundle.exported_at).toBeUndefined();
    expect(bundle.conversations).toHaveLength(1);
    expect(bundle.conversations[0].agent).toBe('parth');
  });

  it('keeps version and exported_at when present and accepts nala', () => {
    const bundle = parseConversationBundle(
      JSON.stringify({
        version: 1,
        exported_at: 1700,
        conversations: [{ agent: 'nala', title: 'Chat', messages: [] }],
      }),
    );
    expect(bundle.version).toBe(1);
    expect(bundle.exported_at).toBe(1700);
    expect(bundle.conversations[0].agent).toBe('nala');
  });

  it('rejects malformed or non-YUKTEVA files with honest errors', () => {
    expect(() => parseConversationBundle('{nope')).toThrow(/not valid JSON/);
    expect(() => parseConversationBundle('[]')).toThrow(/not a YUKTEVA/);
    expect(() => parseConversationBundle('{}')).toThrow(/not a YUKTEVA/);
    expect(() => parseConversationBundle('{"conversations": []}')).toThrow(/no conversations/);
    expect(() =>
      parseConversationBundle(
        JSON.stringify({ conversations: [{ agent: 'other', messages: [] }] }),
      ),
    ).toThrow(/unknown agent/);
    expect(() =>
      parseConversationBundle(
        JSON.stringify({ conversations: [{ agent: 'parth', messages: 'nope' }] }),
      ),
    ).toThrow(/invalid message list/);
    expect(() =>
      parseConversationBundle(
        JSON.stringify({ conversations: Array.from({ length: 201 }, () => ({})) }),
      ),
    ).toThrow(/too many conversations/);
  });

  it('downloads JSON through a temporary object URL and revokes it', async () => {
    vi.useFakeTimers();
    const createDescriptor = Object.getOwnPropertyDescriptor(URL, 'createObjectURL');
    const revokeDescriptor = Object.getOwnPropertyDescriptor(URL, 'revokeObjectURL');
    const createObjectURL = vi.fn((_blob: Blob) => 'blob:export-1');
    const revokeObjectURL = vi.fn();
    Object.defineProperty(URL, 'createObjectURL', {
      value: createObjectURL,
      configurable: true,
      writable: true,
    });
    Object.defineProperty(URL, 'revokeObjectURL', {
      value: revokeObjectURL,
      configurable: true,
      writable: true,
    });
    const anchors: HTMLAnchorElement[] = [];
    const click = vi
      .spyOn(HTMLAnchorElement.prototype, 'click')
      .mockImplementation(function (this: HTMLAnchorElement) {
        anchors.push(this);
      });

    try {
      const bundle: ConversationExportBundle = {
        version: 1,
        conversations: [
          {
            id: 'conv-1',
            title: 'Exported',
            agent: 'parth',
            messages: [],
            created_at: 1,
            updated_at: 2,
          },
        ],
      };
      downloadConversationBundle(bundle, 'yukteva-test.json');

      expect(createObjectURL).toHaveBeenCalledTimes(1);
      const blob = createObjectURL.mock.calls[0][0] as Blob;
      expect(blob.type).toBe('application/json');
      expect(JSON.parse(await blob.text())).toEqual(bundle);
      expect(click).toHaveBeenCalledTimes(1);
      expect(anchors).toHaveLength(1);
      expect(anchors[0].download).toBe('yukteva-test.json');
      expect(anchors[0].href).toBe('blob:export-1');
      expect(document.body.contains(anchors[0])).toBe(false);
      expect(revokeObjectURL).not.toHaveBeenCalled();

      vi.advanceTimersByTime(1000);
      expect(revokeObjectURL).toHaveBeenCalledWith('blob:export-1');
    } finally {
      if (createDescriptor) Object.defineProperty(URL, 'createObjectURL', createDescriptor);
      else delete (URL as unknown as Record<string, unknown>).createObjectURL;
      if (revokeDescriptor) Object.defineProperty(URL, 'revokeObjectURL', revokeDescriptor);
      else delete (URL as unknown as Record<string, unknown>).revokeObjectURL;
    }
  });
});
