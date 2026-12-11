import type { SynthesisOutcome, Synthesizer } from "./synthesizer";
import type { WorkerMessage, TTSDevice, TTSDtype } from "./browserTTS/types";
import { encodeWavPcm16 } from "./wav";

interface PendingRequest {
  resolve: (outcome: SynthesisOutcome) => void;
}

/**
 * Browser-side TTS synthesizer using a Web Worker running Kokoro.js.
 * Manages worker lifecycle, cancellation via generation counter,
 * and encodes raw PCM to WAV for the audio element.
 */
export function createBrowserSynthesizer(): Synthesizer & {
  getDevice(): TTSDevice | null;
  getDtype(): TTSDtype | null;
} {
  const pending = new Map<string, PendingRequest>();
  let generation = 0;
  /** Set when the worker itself failed; no request it was given will be answered. */
  let workerError: string | null = null;
  let device: TTSDevice | null = null;
  let dtype: TTSDtype | null = null;

  const worker = new Worker(
    new URL("./browserTTS/worker.ts", import.meta.url),
    { type: "module" },
  );

  worker.onmessage = (e: MessageEvent<WorkerMessage>) => {
    const msg = e.data;

    switch (msg.type) {
      case "device":
        device = msg.device;
        dtype = msg.dtype;
        break;

      case "audio": {
        const req = pending.get(msg.requestId);
        if (!req) break;
        pending.delete(msg.requestId);

        const audio = new Float32Array(msg.audioData);
        const durationMs = Math.round((audio.length / msg.sampleRate) * 1000);
        req.resolve({
          kind: "audio",
          audio: { rawAudio: encodeWavPcm16(audio, msg.sampleRate), mimeType: "audio/wav", duration_ms: durationMs },
        });
        break;
      }

      case "skipped": {
        const req = pending.get(msg.requestId);
        if (!req) break;
        pending.delete(msg.requestId);
        req.resolve({ kind: "skipped" });
        break;
      }

      case "error": {
        const req = pending.get(msg.requestId);
        if (!req) break;
        pending.delete(msg.requestId);

        if (msg.error === "cancelled") {
          req.resolve({ kind: "cancelled" });
        } else {
          console.error(`[BrowserSynth] Worker error:`, msg.error);
          req.resolve({ kind: "failed", error: msg.error, recoverable: true });
        }
        break;
      }
    }
  };

  worker.onerror = (e) => {
    workerError = e.message || "Worker failed to load";
    for (const [id, req] of pending) {
      req.resolve({ kind: "failed", error: workerError, recoverable: true });
      pending.delete(id);
    }
  };

  function synthesize(
    blockIdx: number,
    text: string,
    _documentId: string,
    _model: string,
    voice: string,
  ): Promise<SynthesisOutcome> {
    if (workerError) return Promise.resolve({ kind: "failed", error: workerError, recoverable: true });
    const requestId = crypto.randomUUID();

    return new Promise((resolve) => {
      pending.set(requestId, { resolve });

      worker.postMessage({
        type: "synthesize",
        text,
        voice,
        requestId,
        generation,
        blockIdx,
      });
    });
  }

  function cancelAll() {
    generation++;
    worker.postMessage({ type: "cancel", generation });

    for (const [id, req] of pending) {
      req.resolve({ kind: "cancelled" });
      pending.delete(id);
    }
  }

  function destroy() {
    cancelAll();
    worker.terminate();
  }

  return {
    synthesize,
    cancelAll,
    destroy,
    getDevice: () => device,
    getDtype: () => dtype,
  };
}

export type BrowserSynthesizerInstance = ReturnType<typeof createBrowserSynthesizer>;
