/**
 * Microphone capture for the lightweight local voice tier.
 *
 * The runtime accepts raw 16 kHz mono signed 16-bit little-endian PCM, so this
 * module captures through WebAudio, downmixes to one channel and resamples in
 * JavaScript. An AudioWorklet is used when WebView2 supports it, with a
 * ScriptProcessor fallback. Nothing is uploaded: the PCM buffer goes straight
 * to the local runtime through the Tauri bridge.
 */

export const TARGET_SAMPLE_RATE = 16_000;
export const MAX_RECORD_SECONDS = 60;

const WORKLET_SOURCE = `
class YuktevaCaptureProcessor extends AudioWorkletProcessor {
  process(inputs) {
    const input = inputs[0];
    const channel = input && input[0];
    if (channel && channel.length) {
      this.port.postMessage(channel.slice(0));
    }
    return true;
  }
}
registerProcessor('yukteva-capture', YuktevaCaptureProcessor);
`;

export class VoiceCaptureError extends Error {
  readonly code: string;

  constructor(code: string, message: string) {
    super(message);
    this.name = 'VoiceCaptureError';
    this.code = code;
  }
}

export function isVoiceCaptureSupported(): boolean {
  return (
    typeof window !== 'undefined' &&
    typeof navigator !== 'undefined' &&
    typeof navigator.mediaDevices?.getUserMedia === 'function' &&
    typeof window.AudioContext === 'function'
  );
}

/** Box-average resampling to 16 kHz. Handles 44.1/48 kHz WebView2 rates. */
export function downsampleTo16k(samples: Float32Array, inputRate: number): Float32Array {
  if (!Number.isFinite(inputRate) || inputRate <= 0) {
    throw new VoiceCaptureError('unsupported', 'The microphone reported an invalid sample rate.');
  }
  if (samples.length === 0) return new Float32Array(0);
  if (Math.round(inputRate) === TARGET_SAMPLE_RATE) return samples.slice();
  const ratio = inputRate / TARGET_SAMPLE_RATE;
  const length = Math.max(1, Math.floor(samples.length / ratio));
  const output = new Float32Array(length);
  for (let index = 0; index < length; index += 1) {
    const start = Math.floor(index * ratio);
    const end = Math.min(
      samples.length,
      Math.max(start + 1, Math.floor((index + 1) * ratio)),
    );
    let sum = 0;
    for (let cursor = start; cursor < end; cursor += 1) sum += samples[cursor];
    output[index] = sum / (end - start);
  }
  return output;
}

/** Convert normalized float samples to little-endian signed 16-bit PCM. */
export function floatToPcm16(samples: Float32Array): ArrayBuffer {
  const buffer = new ArrayBuffer(samples.length * 2);
  const view = new DataView(buffer);
  for (let index = 0; index < samples.length; index += 1) {
    const sample = Number.isFinite(samples[index]) ? samples[index] : 0;
    const clamped = Math.max(-1, Math.min(1, sample));
    const value = clamped < 0 ? clamped * 0x8000 : clamped * 0x7fff;
    view.setInt16(index * 2, Math.round(value), true);
  }
  return buffer;
}

export function pcm16DurationSeconds(bytes: number): number {
  return Math.max(0, bytes) / (TARGET_SAMPLE_RATE * 2);
}

function mapMicrophoneError(error: unknown): VoiceCaptureError {
  const name =
    error && typeof error === 'object' && 'name' in error
      ? String((error as { name?: unknown }).name)
      : '';
  switch (name) {
    case 'NotAllowedError':
    case 'PermissionDeniedError':
    case 'SecurityError':
      return new VoiceCaptureError(
        'permission_denied',
        'Microphone access was denied. Allow it in Windows privacy settings, then try again.',
      );
    case 'NotFoundError':
    case 'DevicesNotFoundError':
      return new VoiceCaptureError(
        'no_microphone',
        'No microphone was found. Connect one and try again.',
      );
    case 'NotReadableError':
    case 'TrackStartError':
      return new VoiceCaptureError(
        'microphone_busy',
        'The microphone could not be opened. Another app may be using it.',
      );
    default:
      return new VoiceCaptureError(
        'capture_failed',
        error instanceof Error && error.message
          ? `Could not start recording: ${error.message}`
          : 'Could not start recording from the microphone.',
      );
  }
}

type CaptureNode = AudioWorkletNode | ScriptProcessorNode;

/** One recording session. Call `start()`, then `stop()` or `cancel()`. */
export class VoiceRecorder {
  private stream: MediaStream | null = null;
  private context: AudioContext | null = null;
  private source: MediaStreamAudioSourceNode | null = null;
  private node: CaptureNode | null = null;
  private gain: GainNode | null = null;
  private chunks: Float32Array[] = [];
  private inputRate = TARGET_SAMPLE_RATE;
  private startedAt: number | null = null;
  private totalSamples = 0;
  private stopped = false;

  get seconds(): number {
    if (this.startedAt === null) return 0;
    return Math.min(MAX_RECORD_SECONDS, (performance.now() - this.startedAt) / 1000);
  }

  async start(): Promise<void> {
    if (this.context || this.stream) {
      throw new VoiceCaptureError('already_recording', 'A recording is already in progress.');
    }
    if (!isVoiceCaptureSupported()) {
      throw new VoiceCaptureError(
        'unsupported',
        'Microphone capture is not supported in this environment.',
      );
    }

    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          channelCount: 1,
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      });
    } catch (error) {
      throw mapMicrophoneError(error);
    }

    let context: AudioContext;
    try {
      context = new window.AudioContext();
      await context.resume();
    } catch (error) {
      for (const track of stream.getTracks()) track.stop();
      throw new VoiceCaptureError(
        'audio_context_failed',
        error instanceof Error
          ? `Could not start audio processing: ${error.message}`
          : 'Could not start audio processing.',
      );
    }

    this.stream = stream;
    this.context = context;
    this.inputRate = context.sampleRate || TARGET_SAMPLE_RATE;
    this.chunks = [];
    this.totalSamples = 0;
    this.stopped = false;
    this.startedAt = performance.now();

    const maxSamples = Math.ceil(MAX_RECORD_SECONDS * this.inputRate);
    this.source = context.createMediaStreamSource(stream);

    let node: CaptureNode | null = null;
    if (context.audioWorklet && typeof AudioWorkletNode !== 'undefined') {
      let moduleUrl: string | null = null;
      try {
        moduleUrl = URL.createObjectURL(
          new Blob([WORKLET_SOURCE], { type: 'application/javascript' }),
        );
        await context.audioWorklet.addModule(moduleUrl);
        const worklet = new AudioWorkletNode(context, 'yukteva-capture');
        worklet.port.onmessage = (event: MessageEvent) => {
          const data: unknown = event.data;
          if (data instanceof Float32Array) this.push(data, maxSamples);
        };
        node = worklet;
      } catch {
        node = null;
      } finally {
        if (moduleUrl) URL.revokeObjectURL(moduleUrl);
      }
    }

    if (!node) {
      const processor = context.createScriptProcessor(4096, 1, 1);
      processor.onaudioprocess = (event) => {
        this.push(new Float32Array(event.inputBuffer.getChannelData(0)), maxSamples);
      };
      node = processor;
    }

    const gain = context.createGain();
    gain.gain.value = 0;
    this.source.connect(node);
    node.connect(gain);
    gain.connect(context.destination);
    this.node = node;
    this.gain = gain;
  }

  private push(samples: Float32Array, maxSamples: number): void {
    if (this.stopped) return;
    const remaining = maxSamples - this.totalSamples;
    if (remaining <= 0) return;
    const chunk =
      samples.length > remaining ? samples.subarray(0, remaining) : samples;
    if (chunk.length === 0) return;
    this.chunks.push(new Float32Array(chunk));
    this.totalSamples += chunk.length;
  }

  private teardown(): void {
    try {
      if (this.node) {
        if ('port' in this.node) this.node.port.onmessage = null;
        if ('onaudioprocess' in this.node) this.node.onaudioprocess = null;
        this.node.disconnect();
      }
      this.gain?.disconnect();
      this.source?.disconnect();
    } catch {
      // Nodes may already be disconnected by the browser.
    }
    if (this.stream) {
      for (const track of this.stream.getTracks()) track.stop();
    }
    if (this.context) {
      void this.context.close().catch(() => {});
    }
    this.node = null;
    this.gain = null;
    this.source = null;
    this.stream = null;
    this.context = null;
    this.startedAt = null;
  }

  /** Stop capture and return 16 kHz mono s16le PCM. */
  async stop(): Promise<ArrayBuffer> {
    if (this.stopped) return new ArrayBuffer(0);
    this.stopped = true;
    const chunks = this.chunks;
    const inputRate = this.inputRate;
    this.chunks = [];
    this.teardown();

    const total = chunks.reduce((sum, chunk) => sum + chunk.length, 0);
    const merged = new Float32Array(total);
    let offset = 0;
    for (const chunk of chunks) {
      merged.set(chunk, offset);
      offset += chunk.length;
    }
    return floatToPcm16(downsampleTo16k(merged, inputRate));
  }

  /** Discard the recording and release the microphone immediately. */
  cancel(): void {
    this.stopped = true;
    this.chunks = [];
    this.teardown();
  }
}
