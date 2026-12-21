import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  ATTACHMENT_BLOB_CACHE_LIMIT,
  attachmentUrlCacheSize,
  clearAttachmentUrlCache,
  getCachedAttachmentUrl,
} from './attachmentCache';

let counter = 0;
let createObjectURL: ReturnType<typeof vi.fn>;
let revokeObjectURL: ReturnType<typeof vi.fn>;
let createDescriptor: PropertyDescriptor | undefined;
let revokeDescriptor: PropertyDescriptor | undefined;

beforeEach(() => {
  counter = 0;
  createObjectURL = vi.fn(() => `blob:cache-${++counter}`);
  revokeObjectURL = vi.fn();
  createDescriptor = Object.getOwnPropertyDescriptor(URL, 'createObjectURL');
  revokeDescriptor = Object.getOwnPropertyDescriptor(URL, 'revokeObjectURL');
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
  clearAttachmentUrlCache();
});

afterEach(() => {
  clearAttachmentUrlCache();
  if (createDescriptor) Object.defineProperty(URL, 'createObjectURL', createDescriptor);
  else delete (URL as unknown as Record<string, unknown>).createObjectURL;
  if (revokeDescriptor) Object.defineProperty(URL, 'revokeObjectURL', revokeDescriptor);
  else delete (URL as unknown as Record<string, unknown>).revokeObjectURL;
  vi.restoreAllMocks();
});

describe('attachment blob URL cache', () => {
  it('deduplicates concurrent loads and reuses cached URLs', async () => {
    const loader = vi.fn().mockResolvedValue(new Blob(['a'], { type: 'image/png' }));
    const [first, second] = await Promise.all([
      getCachedAttachmentUrl('img-1', loader),
      getCachedAttachmentUrl('img-1', loader),
    ]);
    expect(first).toBe('blob:cache-1');
    expect(second).toBe('blob:cache-1');
    expect(loader).toHaveBeenCalledTimes(1);
    expect(createObjectURL).toHaveBeenCalledTimes(1);

    const third = await getCachedAttachmentUrl('img-1', loader);
    expect(third).toBe('blob:cache-1');
    expect(loader).toHaveBeenCalledTimes(1);
    expect(attachmentUrlCacheSize()).toBe(1);
  });

  it('evicts least-recently-used URLs once the bound is exceeded', async () => {
    const loader = vi.fn().mockResolvedValue(new Blob(['x'], { type: 'image/png' }));
    await getCachedAttachmentUrl('oldest', loader);
    for (let index = 1; index < ATTACHMENT_BLOB_CACHE_LIMIT; index += 1) {
      await getCachedAttachmentUrl(`img-${index}`, loader);
    }
    // Touch the oldest entry so the next insertion evicts img-1 instead.
    await getCachedAttachmentUrl('oldest', loader);
    await getCachedAttachmentUrl('newest', loader);

    expect(attachmentUrlCacheSize()).toBe(ATTACHMENT_BLOB_CACHE_LIMIT);
    expect(revokeObjectURL).toHaveBeenCalledTimes(1);
    expect(revokeObjectURL).toHaveBeenCalledWith('blob:cache-2');
    expect(createObjectURL).toHaveBeenCalledTimes(ATTACHMENT_BLOB_CACHE_LIMIT + 1);
  });

  it('does not cache failures and revokes everything on clear', async () => {
    const failing = vi.fn().mockRejectedValue(new Error('missing'));
    expect(await getCachedAttachmentUrl('missing', failing)).toBeNull();
    expect(attachmentUrlCacheSize()).toBe(0);
    expect(createObjectURL).not.toHaveBeenCalled();

    const loader = vi.fn().mockResolvedValue(new Blob(['x'], { type: 'image/png' }));
    expect(await getCachedAttachmentUrl('img-ok', loader)).toBe('blob:cache-1');
    clearAttachmentUrlCache();
    expect(attachmentUrlCacheSize()).toBe(0);
    expect(revokeObjectURL).toHaveBeenCalledWith('blob:cache-1');
  });
});
