import { describe, expect, it, vi } from 'vitest';
import {
  attachmentFileName,
  fileToBase64,
  MAX_IMAGE_BYTES,
  uploadAttachmentFile,
  validateImageFile,
} from './attachments';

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
});
