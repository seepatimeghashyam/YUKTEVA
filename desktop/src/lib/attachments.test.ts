import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  attachmentFileName,
  DOWNSCALE_MIN_BYTES,
  DOWNSCALE_QUALITY,
  fileToBase64,
  MAX_IMAGE_BYTES,
  prepareImageForUpload,
  scaledImageDimensions,
  uploadAttachmentFile,
  validateImageFile,
} from './attachments';

afterEach(() => {
  vi.restoreAllMocks();
});

describe('image attachment helpers', () => {
  it('accepts supported image types and rejects empty, oversized, or unsupported files', () => {
    expect(
      validateImageFile(new File([new Uint8Array([1])], 'photo.png', { type: 'image/png' })),
    ).toBeNull();
    expect(
      validateImageFile(new File([new Uint8Array([1])], 'photo.webp', { type: 'image/webp' })),
    ).toBeNull();
    expect(
      validateImageFile(new File([new Uint8Array([1])], 'notes.txt', { type: 'text/plain' })),
    ).toMatch(/Unsupported image type/i);
    expect(
      validateImageFile(new File([], 'empty.png', { type: 'image/png' })),
    ).toMatch(/empty/i);
    expect(
      validateImageFile(
        new File([new Uint8Array([1])], 'huge.png', { type: 'image/png' }),
      ),
    ).toBeNull();
    const huge = new File([new Uint8Array([1])], 'huge.png', { type: 'image/png' });
    Object.defineProperty(huge, 'size', { value: MAX_IMAGE_BYTES + 1 });
    expect(validateImageFile(huge)).toMatch(/limit is 12 MB/i);
  });

  it('normalizes upload filenames to an allowed extension', () => {
    expect(
      attachmentFileName(new File(['x'], 'My Photo.JPG', { type: 'image/jpeg' })),
    ).toBe('My Photo.jpg');
    expect(
      attachmentFileName(new File(['x'], 'photo.txt', { type: 'image/jpeg' })),
    ).toBe('photo.jpg');
    expect(
      attachmentFileName(new File(['x'], 'screenshot', { type: 'image/png' })),
    ).toBe('screenshot.png');
  });

  it('encodes file bytes and delegates uploads to the adapter', async () => {
    const file = new File([new Uint8Array([104, 105])], 'hi.png', { type: 'image/png' });
    const base64 = await fileToBase64(file);
    expect(base64).toBe('aGk=');

    const uploadAttachment = vi.fn().mockResolvedValue({
      ok: true,
      attachment: { id: 'img-1', kind: 'image', name: 'hi.png' },
      url: '/v1/attachments/img-1',
    });
    const result = await uploadAttachmentFile({ uploadAttachment }, file);
    expect(uploadAttachment).toHaveBeenCalledWith('hi.png', 'aGk=');
    expect(result.attachment.id).toBe('img-1');

    await expect(
      uploadAttachmentFile(
        { uploadAttachment },
        new File(['x'], 'notes.txt', { type: 'text/plain' }),
      ),
    ).rejects.toMatchObject({ code: 'invalid_attachment' });
    expect(uploadAttachment).toHaveBeenCalledTimes(1);
  });

  it('computes bounded image dimensions while preserving aspect ratio', () => {
    expect(scaledImageDimensions(4096, 2048, 2048)).toEqual({ width: 2048, height: 1024 });
    expect(scaledImageDimensions(3000, 4000, 2048)).toEqual({ width: 1536, height: 2048 });
    expect(scaledImageDimensions(1024, 768, 2048)).toEqual({ width: 1024, height: 768 });
  });

  it('keeps originals for disabled, small, animated, or undecodable images', async () => {
    const tiny = new File([new Uint8Array([1, 2, 3])], 'small.png', { type: 'image/png' });
    const small = await prepareImageForUpload(tiny);
    expect(small.file).toBe(tiny);
    expect(small.downscaled).toBe(false);
    expect(small.reason).toBe('small');

    const largeBytes = new Uint8Array(DOWNSCALE_MIN_BYTES + 1);
    const png = new File([largeBytes], 'large.png', { type: 'image/png' });
    const disabled = await prepareImageForUpload(png, { downscale: false });
    expect(disabled.file).toBe(png);
    expect(disabled.reason).toBe('disabled');

    const gif = new File([largeBytes], 'animated.gif', { type: 'image/gif' });
    const unsupported = await prepareImageForUpload(gif);
    expect(unsupported.file).toBe(gif);
    expect(unsupported.reason).toBe('unsupported');

    const unavailable = await prepareImageForUpload(png);
    expect(unavailable.file).toBe(png);
    expect(unavailable.downscaled).toBe(false);
    expect(unavailable.reason).toBe('unavailable');
  });

  it('downscales large decodable images when the result is smaller', async () => {
    const close = vi.fn();
    const drawImage = vi.fn();
    const fillRect = vi.fn();
    const originalCreateImageBitmap = Object.getOwnPropertyDescriptor(
      globalThis,
      'createImageBitmap',
    );
    Object.defineProperty(globalThis, 'createImageBitmap', {
      value: vi.fn().mockResolvedValue({ width: 4096, height: 2048, close }),
      configurable: true,
      writable: true,
    });
    const getContext = vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
      imageSmoothingEnabled: false,
      imageSmoothingQuality: 'low',
      fillStyle: '',
      fillRect,
      drawImage,
    } as unknown as CanvasRenderingContext2D);
    const toBlob = vi
      .spyOn(HTMLCanvasElement.prototype, 'toBlob')
      .mockImplementation((callback, type) => {
        callback(new Blob([new Uint8Array(4096)], { type: type || 'image/png' }));
      });

    try {
      const file = new File(
        [new Uint8Array(DOWNSCALE_MIN_BYTES + 1)],
        'Photo.JPG',
        { type: 'image/jpeg', lastModified: 42 },
      );
      const result = await prepareImageForUpload(file);
      expect(result.downscaled).toBe(true);
      expect(result.reason).toBe('downscaled');
      expect(result.originalBytes).toBe(DOWNSCALE_MIN_BYTES + 1);
      expect(result.outputWidth).toBe(2048);
      expect(result.outputHeight).toBe(1024);
      expect(result.file.name).toBe('Photo.jpg');
      expect(result.file.type).toBe('image/jpeg');
      expect(result.file.size).toBe(4096);
      expect(fillRect).toHaveBeenCalledWith(0, 0, 2048, 1024);
      expect(drawImage).toHaveBeenCalledWith(expect.anything(), 0, 0, 2048, 1024);
      expect(toBlob).toHaveBeenCalledWith(expect.any(Function), 'image/jpeg', DOWNSCALE_QUALITY);
      expect(close).toHaveBeenCalledTimes(1);

      toBlob.mockImplementation((callback, type) => {
        callback(
          new Blob([new Uint8Array(DOWNSCALE_MIN_BYTES + 10)], { type: type || 'image/png' }),
        );
      });
      const larger = await prepareImageForUpload(file);
      expect(larger.file).toBe(file);
      expect(larger.downscaled).toBe(false);
      expect(larger.reason).toBe('not_smaller');
    } finally {
      getContext.mockRestore();
      toBlob.mockRestore();
      if (originalCreateImageBitmap) {
        Object.defineProperty(globalThis, 'createImageBitmap', originalCreateImageBitmap);
      } else {
        delete (globalThis as Record<string, unknown>).createImageBitmap;
      }
    }
  });
});
