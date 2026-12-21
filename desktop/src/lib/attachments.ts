import { BackendError, bytesToBase64, type AttachmentUploadResult, type BackendAdapter } from './backend';

export const MAX_IMAGE_BYTES = 12 * 1024 * 1024;

export const IMAGE_ACCEPT = 'image/png,image/jpeg,image/webp,image/gif,image/bmp,.png,.jpg,.jpeg,.webp,.gif,.bmp';

const MIME_TO_EXT: Record<string, string> = {
  'image/png': '.png',
  'image/jpeg': '.jpg',
  'image/jpg': '.jpg',
  'image/webp': '.webp',
  'image/gif': '.gif',
  'image/bmp': '.bmp',
  'image/x-ms-bmp': '.bmp',
};

const ALLOWED_EXTS = new Set(['.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp']);

function extensionOf(name: string): string {
  const match = /\.[a-z0-9]+$/i.exec(name.trim());
  return match ? match[0].toLowerCase() : '';
}

function baseNameOf(name: string): string {
  const cleaned = name.replace(/[\u0000-\u001f\u007f]/g, '').replace(/[\\/]+/g, ' ').trim();
  if (!cleaned) return 'image';
  const withoutExt = cleaned.replace(/\.[a-z0-9]+$/i, '').trim() || 'image';
  return withoutExt.slice(0, 80);
}

/** Validate a user-selected image before uploading it to the local runtime. */
export function validateImageFile(file: File): string | null {
  if (file.size <= 0) return 'That image is empty.';
  if (file.size > MAX_IMAGE_BYTES) {
    const megabytes = (file.size / (1024 * 1024)).toFixed(1);
    return `That image is ${megabytes} MB. The limit is 12 MB.`;
  }
  const type = (file.type || '').toLowerCase();
  const ext = extensionOf(file.name || '');
  if (type) {
    if (MIME_TO_EXT[type]) return null;
    return `Unsupported image type (${type}). Use PNG, JPEG, WebP, GIF, or BMP.`;
  }
  if (ALLOWED_EXTS.has(ext)) return null;
  return 'Unsupported image type. Use PNG, JPEG, WebP, GIF, or BMP.';
}

/** Normalized upload filename with an allowed extension matching the MIME type. */
export function attachmentFileName(file: File): string {
  const type = (file.type || '').toLowerCase();
  const extFromType = MIME_TO_EXT[type] ?? '';
  const original = (file.name || '').trim();
  const ext = extensionOf(original);
  const base = baseNameOf(original);
  const chosenExt = ALLOWED_EXTS.has(ext) ? ext : extFromType || '.png';
  return `${base}${chosenExt}`;
}

export function readFileBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new BackendError('Could not read the selected image.', 'read_failed'));
    reader.onload = () => {
      const result = typeof reader.result === 'string' ? reader.result : '';
      const comma = result.indexOf(',');
      if (comma < 0 || comma === result.length - 1) {
        reject(new BackendError('Could not read the selected image.', 'read_failed'));
        return;
      }
      resolve(result.slice(comma + 1));
    };
    reader.readAsDataURL(file);
  });
}

export async function fileToBase64(file: File): Promise<string> {
  if (typeof file.arrayBuffer === 'function') {
    const buffer = await file.arrayBuffer();
    return bytesToBase64(new Uint8Array(buffer));
  }
  return readFileBase64(file);
}

export async function uploadAttachmentFile(
  adapter: Pick<BackendAdapter, 'uploadAttachment'>,
  file: File,
): Promise<AttachmentUploadResult> {
  const problem = validateImageFile(file);
  if (problem) throw new BackendError(problem, 'invalid_attachment');
  const base64 = await fileToBase64(file);
  return adapter.uploadAttachment(attachmentFileName(file), base64);
}
