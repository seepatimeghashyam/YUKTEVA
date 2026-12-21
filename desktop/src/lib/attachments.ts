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

export const MAX_IMAGE_DIMENSION = 2048;
/** Small images are uploaded untouched to avoid decode/re-encode work. */
export const DOWNSCALE_MIN_BYTES = 512 * 1024;
/** Larger static images are re-encoded even when already within max dimensions. */
export const DOWNSCALE_RECOMPRESS_BYTES = 3 * 1024 * 1024;
export const DOWNSCALE_QUALITY = 0.85;

export type ImagePreparationReason =
  | 'downscaled'
  | 'disabled'
  | 'small'
  | 'unsupported'
  | 'unavailable'
  | 'failed'
  | 'not_smaller';

export interface ImagePreparationResult {
  file: File;
  downscaled: boolean;
  originalBytes: number;
  bytes: number;
  reason: ImagePreparationReason;
  width?: number;
  height?: number;
  outputWidth?: number;
  outputHeight?: number;
}

const DOWNSCALE_MIME = new Set(['image/png', 'image/jpeg', 'image/webp']);

function downscaleMime(file: File): string | null {
  const type = (file.type || '').toLowerCase();
  if (type === 'image/jpg') return 'image/jpeg';
  if (DOWNSCALE_MIME.has(type)) return type;
  if (type) return null;
  const ext = extensionOf(file.name || '');
  if (ext === '.jpg' || ext === '.jpeg') return 'image/jpeg';
  if (ext === '.png') return 'image/png';
  if (ext === '.webp') return 'image/webp';
  return null;
}

export function scaledImageDimensions(
  width: number,
  height: number,
  maxDimension = MAX_IMAGE_DIMENSION,
): { width: number; height: number } {
  const cleanWidth = Math.max(0, Math.floor(width));
  const cleanHeight = Math.max(0, Math.floor(height));
  const longest = Math.max(cleanWidth, cleanHeight);
  if (longest <= 0 || longest <= maxDimension) {
    return { width: cleanWidth, height: cleanHeight };
  }
  const scale = maxDimension / longest;
  return {
    width: Math.max(1, Math.round(cleanWidth * scale)),
    height: Math.max(1, Math.round(cleanHeight * scale)),
  };
}

function nameWithExtension(file: File, mime: string): string {
  const name = attachmentFileName(file);
  const desiredExt = MIME_TO_EXT[mime] ?? extensionOf(name) ?? '.png';
  const base = name.replace(/\.[a-z0-9]+$/i, '') || baseNameOf(file.name || '');
  return `${base}${desiredExt}`;
}

interface DecodedImage {
  source: CanvasImageSource;
  width: number;
  height: number;
  cleanup: () => void;
}

async function decodeImageFile(file: File): Promise<DecodedImage | null> {
  const createBitmap = (
    globalThis as typeof globalThis & {
      createImageBitmap?: (source: Blob) => Promise<ImageBitmap>;
    }
  ).createImageBitmap;
  if (typeof createBitmap === 'function') {
    try {
      const bitmap = await createBitmap(file);
      if (bitmap && bitmap.width > 0 && bitmap.height > 0) {
        return {
          source: bitmap,
          width: bitmap.width,
          height: bitmap.height,
          cleanup: () => {
            if (typeof bitmap.close === 'function') bitmap.close();
          },
        };
      }
      if (typeof bitmap?.close === 'function') bitmap.close();
    } catch {
      // Fall back to an HTMLImageElement below when available.
    }
  }
  if (
    typeof Image === 'undefined' ||
    typeof document === 'undefined' ||
    typeof URL === 'undefined' ||
    typeof URL.createObjectURL !== 'function'
  ) {
    return null;
  }
  let url: string | null = null;
  try {
    url = URL.createObjectURL(file);
    const image = new Image();
    await new Promise<void>((resolve, reject) => {
      image.onload = () => resolve();
      image.onerror = () => reject(new Error('decode_failed'));
      image.src = url as string;
    });
    if (!image.naturalWidth || !image.naturalHeight) {
      if (url && typeof URL.revokeObjectURL === 'function') URL.revokeObjectURL(url);
      return null;
    }
    const objectUrl = url;
    return {
      source: image,
      width: image.naturalWidth,
      height: image.naturalHeight,
      cleanup: () => {
        if (typeof URL.revokeObjectURL === 'function') URL.revokeObjectURL(objectUrl);
      },
    };
  } catch {
    if (url && typeof URL.revokeObjectURL === 'function') URL.revokeObjectURL(url);
    return null;
  }
}

function canvasToBlob(
  canvas: HTMLCanvasElement,
  mime: string,
  quality?: number,
): Promise<Blob | null> {
  if (typeof canvas.toBlob !== 'function') return Promise.resolve(null);
  return new Promise((resolve) => {
    try {
      canvas.toBlob((blob) => resolve(blob), mime, quality);
    } catch {
      resolve(null);
    }
  });
}

/**
 * Optionally downscale/re-encode a selected image in the browser before upload.
 *
 * Best effort and honest: images below the small threshold, animated GIFs/BMPs,
 * or cases where decoding/encoding is unavailable or produces a larger file
 * are returned unchanged so uploads never fake success or reduce quality blindly.
 */
export async function prepareImageForUpload(
  file: File,
  options: { downscale?: boolean; maxDimension?: number; maxBytes?: number } = {},
): Promise<ImagePreparationResult> {
  const originalBytes = file.size;
  const unchanged = (reason: ImagePreparationReason, extra?: Partial<ImagePreparationResult>): ImagePreparationResult => ({
    file,
    downscaled: false,
    originalBytes,
    bytes: originalBytes,
    reason,
    ...extra,
  });

  if (options.downscale === false) return unchanged('disabled');
  if (originalBytes <= 0 || originalBytes < DOWNSCALE_MIN_BYTES) return unchanged('small');
  const mime = downscaleMime(file);
  if (!mime) return unchanged('unsupported');
  if (typeof document === 'undefined') return unchanged('unavailable');

  const decoded = await decodeImageFile(file);
  if (!decoded) return unchanged('unavailable');
  try {
    const maxDimension = Math.max(1, options.maxDimension ?? MAX_IMAGE_DIMENSION);
    const recompressBytes = Math.max(1, options.maxBytes ?? DOWNSCALE_RECOMPRESS_BYTES);
    const scaled = scaledImageDimensions(decoded.width, decoded.height, maxDimension);
    const resized = scaled.width !== decoded.width || scaled.height !== decoded.height;
    if (!resized && originalBytes <= recompressBytes) {
      return unchanged('small', { width: decoded.width, height: decoded.height });
    }

    const canvas = document.createElement('canvas');
    canvas.width = scaled.width;
    canvas.height = scaled.height;
    const context = canvas.getContext('2d');
    if (!context) {
      return unchanged('unavailable', { width: decoded.width, height: decoded.height });
    }
    context.imageSmoothingEnabled = true;
    if ('imageSmoothingQuality' in context) context.imageSmoothingQuality = 'high';
    if (mime === 'image/jpeg') {
      context.fillStyle = '#ffffff';
      context.fillRect(0, 0, scaled.width, scaled.height);
    }
    context.drawImage(decoded.source, 0, 0, scaled.width, scaled.height);
    const blob = await canvasToBlob(
      canvas,
      mime,
      mime === 'image/png' ? undefined : DOWNSCALE_QUALITY,
    );
    if (!blob || blob.size <= 0 || blob.size >= originalBytes) {
      return unchanged('not_smaller', {
        width: decoded.width,
        height: decoded.height,
        outputWidth: scaled.width,
        outputHeight: scaled.height,
      });
    }
    const outType = blob.type && DOWNSCALE_MIME.has(blob.type.toLowerCase())
      ? blob.type.toLowerCase()
      : mime;
    const prepared = new File([blob], nameWithExtension(file, outType), {
      type: outType,
      lastModified: file.lastModified,
    });
    return {
      file: prepared,
      downscaled: true,
      originalBytes,
      bytes: prepared.size,
      reason: 'downscaled',
      width: decoded.width,
      height: decoded.height,
      outputWidth: scaled.width,
      outputHeight: scaled.height,
    };
  } catch {
    return unchanged('failed');
  } finally {
    decoded.cleanup();
  }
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
