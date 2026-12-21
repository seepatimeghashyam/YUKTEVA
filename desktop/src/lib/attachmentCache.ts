/**
 * Bounded LRU cache of object URLs for authenticated attachment previews.
 *
 * MessageItem components mount/unmount as conversations switch and scroll.
 * Recreating blob URLs on every mount leaks or refetches image bytes, while
 * caching without a bound would grow memory with every attachment viewed.
 * This cache owns the object URL lifecycle: callers must never revoke URLs
 * returned here; eviction and clearAttachmentUrlCache do that.
 */
export const ATTACHMENT_BLOB_CACHE_LIMIT = 24;

type BlobLoader = (attachmentId: string) => Promise<Blob>;

const urls = new Map<string, string>();
const inflight = new Map<string, Promise<string | null>>();
let generation = 0;

function revokeUrl(url: string): void {
  if (typeof URL === 'undefined' || typeof URL.revokeObjectURL !== 'function') return;
  try {
    URL.revokeObjectURL(url);
  } catch {
    // Best-effort cleanup only.
  }
}

function touch(attachmentId: string, url: string): void {
  urls.delete(attachmentId);
  urls.set(attachmentId, url);
}

export function getCachedAttachmentUrl(
  attachmentId: string,
  loadBlob: BlobLoader,
): Promise<string | null> {
  const cached = urls.get(attachmentId);
  if (cached) {
    touch(attachmentId, cached);
    return Promise.resolve(cached);
  }
  const pending = inflight.get(attachmentId);
  if (pending) return pending;

  const startedAt = generation;
  const entry: Promise<string | null> = loadBlob(attachmentId)
    .then((blob) => {
      if (startedAt !== generation) return null;
      if (typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function') return null;
      let url: string;
      try {
        url = URL.createObjectURL(blob);
      } catch {
        return null;
      }
      if (startedAt !== generation) {
        revokeUrl(url);
        return null;
      }
      urls.set(attachmentId, url);
      while (urls.size > ATTACHMENT_BLOB_CACHE_LIMIT) {
        const oldest = urls.keys().next().value as string | undefined;
        if (oldest === undefined) break;
        const oldestUrl = urls.get(oldest);
        urls.delete(oldest);
        if (oldestUrl) revokeUrl(oldestUrl);
      }
      return urls.get(attachmentId) ?? url;
    })
    .catch(() => null)
    .finally(() => {
      if (inflight.get(attachmentId) === entry) inflight.delete(attachmentId);
    });
  inflight.set(attachmentId, entry);
  return entry;
}

/** Revoke all cached URLs and drop in-flight results. Intended for teardown/tests. */
export function clearAttachmentUrlCache(): void {
  generation += 1;
  inflight.clear();
  for (const url of urls.values()) revokeUrl(url);
  urls.clear();
}

export function attachmentUrlCacheSize(): number {
  return urls.size;
}
