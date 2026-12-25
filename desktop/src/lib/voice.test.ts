import { describe, expect, it } from 'vitest';
import type { VoiceStatus } from './backend';
import {
  formatVoiceBytes,
  plainTextForSpeech,
  speechTextForSpeech,
  voiceUnavailableMessage,
} from './voice';
import {
  downsampleTo16k,
  floatToPcm16,
  pcm16DurationSeconds,
  TARGET_SAMPLE_RATE,
  VoiceCaptureError,
} from './voiceCapture';

function voiceStatus(overrides: Partial<VoiceStatus> = {}): VoiceStatus {
  return {
    tier: 'lightweight',
    engine: { name: 'sherpa-onnx', available: true, reason: 'ready' },
    stt: {
      available: false,
      installed: false,
      reason: 'not_installed',
      model: 'moonshine-tiny-en-quantized',
    },
    tts: {
      available: false,
      installed: false,
      reason: 'not_installed',
      model: 'piper-en_US-amy-low-int8',
    },
    install: {
      active: false,
      component: null,
      phase: 'idle',
      downloaded: 0,
      total: 0,
      percent: 0,
      current: null,
      error: null,
    },
    limits: { max_audio_seconds: 60, max_text_chars: 4000, sample_rate: 16000 },
    ...overrides,
  };
}

describe('plainTextForSpeech', () => {
  it('strips markdown, code fences and link targets', () => {
    const markdown = [
      '# Title',
      '',
      '**Bold** and [link](https://example.com) plus `inline`.',
      '',
      '```ts',
      'const secret = 1;',
      '```',
      '',
      '- item one',
      '> quote',
    ].join('\n');
    const text = plainTextForSpeech(markdown);
    expect(text).toContain('Title');
    expect(text).toContain('Bold and link plus inline.');
    expect(text).not.toContain('const secret');
    expect(text).not.toContain('https://');
    expect(text).toContain('item one');
    expect(text).toContain('quote');
  });

  it('truncates long replies on a word boundary', () => {
    const text = plainTextForSpeech('one two three four five', 12);
    expect(text).toBe('one two ...');
    expect(plainTextForSpeech('short reply', 100)).toBe('short reply');
  });

  it('reports truncation at the exact limit and above it', () => {
    const exact = 'a'.repeat(40);
    expect(speechTextForSpeech(exact, 40)).toEqual({ text: exact, truncated: false });
    expect(speechTextForSpeech('short reply', 100)).toEqual({
      text: 'short reply',
      truncated: false,
    });

    const over = speechTextForSpeech('a'.repeat(41), 40);
    expect(over.truncated).toBe(true);
    expect(over.text).toBe(`${'a'.repeat(40)} ...`);
    expect(plainTextForSpeech('a'.repeat(41), 40)).toBe(over.text);

    const markdown = speechTextForSpeech('**bold** ' + 'b'.repeat(30), 20);
    expect(markdown.truncated).toBe(true);
    expect(markdown.text.endsWith(' ...')).toBe(true);
  });
});

describe('formatVoiceBytes', () => {
  it('formats model download sizes', () => {
    expect(formatVoiceBytes(0)).toBe('0 MB');
    expect(formatVoiceBytes(512 * 1024)).toBe('512 KB');
    expect(formatVoiceBytes(1.5 * 1024 * 1024)).toBe('1.5 MB');
    expect(formatVoiceBytes(12.4 * 1024 * 1024)).toBe('12 MB');
  });
});

describe('voiceUnavailableMessage', () => {
  it('explains mock, missing model and ready states honestly', () => {
    expect(voiceUnavailableMessage(null, 'stt')).toMatch(/still starting/i);
    expect(
      voiceUnavailableMessage(
        voiceStatus({
          engine: { name: 'sherpa-onnx', available: false, reason: 'mock_preview' },
        }),
        'stt',
      ),
    ).toMatch(/desktop app/i);
    expect(voiceUnavailableMessage(voiceStatus(), 'stt')).toMatch(/not installed/i);
    expect(voiceUnavailableMessage(voiceStatus(), 'tts')).toMatch(/not installed/i);
    expect(
      voiceUnavailableMessage(
        voiceStatus({
          engine: { name: 'sherpa-onnx', available: false, reason: 'not_installed' },
        }),
        'stt',
      ),
    ).toMatch(/local speech engine is unavailable/i);
    expect(
      voiceUnavailableMessage(
        voiceStatus({
          stt: {
            available: true,
            installed: true,
            reason: 'ready',
            model: 'moonshine-tiny-en-quantized',
          },
        }),
        'stt',
      ),
    ).toBe('');
  });
});

describe('voice capture helpers', () => {
  it('downsamples 48 kHz audio to 16 kHz mono', () => {
    const samples = new Float32Array(4800).fill(0.5);
    const output = downsampleTo16k(samples, 48_000);
    expect(output.length).toBe(1600);
    expect(output[0]).toBeCloseTo(0.5, 6);
    expect(output[output.length - 1]).toBeCloseTo(0.5, 6);
  });

  it('returns a copy unchanged at 16 kHz', () => {
    const samples = new Float32Array([0.1, -0.2, 0.3]);
    const output = downsampleTo16k(samples, TARGET_SAMPLE_RATE);
    expect(Array.from(output)).toEqual(Array.from(samples));
    expect(output).not.toBe(samples);
  });

  it('rejects an invalid sample rate', () => {
    expect(() => downsampleTo16k(new Float32Array(4), 0)).toThrow(VoiceCaptureError);
  });

  it('converts float samples to little-endian 16-bit PCM', () => {
    const buffer = floatToPcm16(new Float32Array([0, 1, -1, 0.5]));
    const view = new DataView(buffer);
    expect(buffer.byteLength).toBe(8);
    expect(view.getInt16(0, true)).toBe(0);
    expect(view.getInt16(2, true)).toBe(32767);
    expect(view.getInt16(4, true)).toBe(-32768);
    expect(view.getInt16(6, true)).toBe(16384);
    expect(pcm16DurationSeconds(32_000)).toBe(1);
  });
});
