// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Capturing an utterance, and encoding it as the only format the server takes.
 *
 * Recording stays in the composer webview; native code only owns its shortcut.
 *
 * `MediaRecorder` is the obvious API and is the wrong one. It produces
 * webm/opus on Chromium, and Lemonade's transcription endpoint accepts WAV --
 * so it would buy a server-side transcode of every dictation. An
 * `AudioWorklet` hands over raw `Float32Array` frames, which is what the WAV
 * encoder below wants anyway.
 */

import type { VoiceConfig } from "./types";

/**
 * The accelerator the OS should be holding for this configuration.
 *
 * Empty when dictation is off, and `rebind_hotkey` reads an empty string as
 * "bind nothing". Without that, `enabled: false` could only ever be advisory:
 * the build default is registered at startup before any configuration has
 * been read. Disabled configurations must not keep an OS shortcut registered.
 */
export function boundAccelerator(config: VoiceConfig): string {
  return config.enabled ? config.hotkey : "";
}

/** 16 kHz mono, which is what Whisper models are trained on and what the
 * `/api/v1/audio/transcriptions` endpoint expects. Asking the `AudioContext`
 * for this rate makes the browser resample, so no resampler is needed here. */
export const SAMPLE_RATE = 16_000;

/**
 * The worklet, as source text rather than as a file.
 *
 * An `AudioWorklet` processor can only be loaded by URL, and every way of
 * producing that URL from a separate file couples this to the bundler:
 * `new URL(..., import.meta.url)` is handled by a Vite plugin that emits the
 * file unbundled, and a `public/` asset is a second place to look that is not
 * type-checked and not covered by any build error. A blob URL has neither
 * problem, and the processor is nine lines.
 *
 * It does nothing but forward frames.
 */
const PROCESSOR_SOURCE = `
class DictationProcessor extends AudioWorkletProcessor {
  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    // A disconnected or silent-by-absence input yields no channel at all,
    // which is not the same as a channel of zeroes and must not be posted as
    // one -- the meter would show silence rather than showing nothing.
    if (channel) this.port.postMessage(channel.slice(0));
    return true;
  }
}
registerProcessor("dictation", DictationProcessor);
`;

/** Root mean square of a block of samples: loudness, near enough, and the
 * one thing the meter needs. */
export function rms(samples: Float32Array): number {
  let total = 0;
  for (const sample of samples) total += sample * sample;
  return Math.sqrt(total / (samples.length || 1));
}

/**
 * A 16-bit mono WAV, header and all.
 *
 * Written out by hand because the browser has no encoder for it -- the only
 * built-in path to a file is `MediaRecorder`, which cannot produce WAV.
 */
export function encodeWav(samples: Float32Array, sampleRate: number): Blob {
  const bytes = new ArrayBuffer(44 + samples.length * 2);
  const view = new DataView(bytes);

  const ascii = (offset: number, text: string): void => {
    for (let i = 0; i < text.length; i += 1) view.setUint8(offset + i, text.charCodeAt(i));
  };

  ascii(0, "RIFF");
  view.setUint32(4, 36 + samples.length * 2, true);
  ascii(8, "WAVE");
  ascii(12, "fmt ");
  view.setUint32(16, 16, true); // PCM header length
  view.setUint16(20, 1, true); // PCM, uncompressed
  view.setUint16(22, 1, true); // mono
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true); // byte rate
  view.setUint16(32, 2, true); // block align
  view.setUint16(34, 16, true); // bits per sample
  ascii(36, "data");
  view.setUint32(40, samples.length * 2, true);

  for (let i = 0; i < samples.length; i += 1) {
    // Clamped before scaling: a sample outside [-1, 1] wraps rather than
    // clips once it is an integer, and a wrapped loud passage is audible as
    // a burst of noise that reads as a broken microphone.
    const clamped = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(44 + i * 2, clamped * 0x7fff, true);
  }

  return new Blob([bytes], { type: "audio/wav" });
}

/** One recording session: the microphone, the worklet, and the buffer. */
export class Recorder {
  private context: AudioContext | null = null;
  private stream: MediaStream | null = null;
  private blocks: Float32Array[] = [];
  /** Set the moment anything asks for the microphone to be released.
   *
   * `start` is several awaits long, and each of them can finish after the
   * user has already cancelled -- a second hotkey press, `Esc`, or the
   * composer's device-open timeout. Without this, a device granted after the cancel is a
   * microphone left open with the recording indicator lit and nobody
   * listening. */
  private abandoned = false;

  private async openStream(): Promise<MediaStream | undefined> {
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
    });
    if (this.abandoned) {
      stream.getTracks().forEach((track) => track.stop());
      return;
    }
    this.stream = stream;

    return stream;
  }

  private async prepareAudio(): Promise<AudioContext> {
    const context = new AudioContext({ sampleRate: SAMPLE_RATE });
    this.context = context;
    const url = URL.createObjectURL(new Blob([PROCESSOR_SOURCE], { type: "text/javascript" }));
    try {
      await context.audioWorklet.addModule(url);
      return context;
    } finally {
      URL.revokeObjectURL(url);
    }
  }

  /** Open the microphone and start buffering. `onLevel` is called for every
   * block, which at 128 frames and 16 kHz is about every 8 ms. */
  async start(onLevel: (level: number) => void): Promise<void> {
    this.abandoned = false;
    try {
      // Compile the processor while Windows opens the device. Either can
      // finish after cancellation, so each resource is owned as soon as it exists.
      const [stream, context] = await Promise.all([this.openStream(), this.prepareAudio()]);
      if (!stream || this.abandoned) return;

      const node = new AudioWorkletNode(context, "dictation");
      node.port.onmessage = (event: MessageEvent<Float32Array>) => {
        if (this.abandoned) return;
        this.blocks.push(event.data);
        onLevel(rms(event.data));
      };
      context.createMediaStreamSource(stream).connect(node);
      // No connection to destination: never play captured speech back.
    } catch (cause) {
      this.discard();
      throw cause;
    }
  }

  /** Stop the microphone and release the device.
   *
   * The buffer is kept so a failed transcription can be retried; discarding it would make
   * "retry" mean "say it again". */
  stop(): void {
    this.abandoned = true;
    this.stream?.getTracks().forEach((track) => track.stop());
    this.stream = null;
    void this.context?.close();
    this.context = null;
  }

  /** Throw the recording away. Cancel, `Esc` and a second hotkey press all
   * reach this, and all three must leave nothing behind. */
  discard(): void {
    this.stop();
    this.blocks = [];
  }

  /** Everything captured so far, as a WAV. */
  take(): Blob {
    const total = this.blocks.reduce((sum, block) => sum + block.length, 0);
    const samples = new Float32Array(total);
    let offset = 0;
    for (const block of this.blocks) {
      samples.set(block, offset);
      offset += block.length;
    }
    return encodeWav(samples, SAMPLE_RATE);
  }

  get seconds(): number {
    return this.blocks.reduce((sum, block) => sum + block.length, 0) / SAMPLE_RATE;
  }
}
