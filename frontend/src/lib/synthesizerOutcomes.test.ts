import { describe, it, expect, vi, afterEach } from "vitest";
import { createBrowserSynthesizer } from "./browserSynthesizer";
import { createServerSynthesizer, type WSBlockStatusMessage } from "./serverSynthesizer";
import type { MainMessage, WorkerMessage } from "./browserTTS/types";

class FakeWorker {
  static instance: FakeWorker;
  onmessage: ((e: MessageEvent<WorkerMessage>) => void) | null = null;
  onerror: ((e: ErrorEvent) => void) | null = null;
  sent: MainMessage[] = [];
  constructor() { FakeWorker.instance = this; }
  postMessage(msg: MainMessage) { this.sent.push(msg); }
  terminate() {}
  reply(msg: WorkerMessage) { this.onmessage?.({ data: msg } as MessageEvent<WorkerMessage>); }
  lastRequestId() { return (this.sent.at(-1) as { requestId: string }).requestId; }
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("browser synthesizer", () => {
  function browserSynth() {
    vi.stubGlobal("Worker", FakeWorker);
    return { synth: createBrowserSynthesizer(), worker: FakeWorker.instance };
  }

  it("gives each block its own outcome", async () => {
    const { synth, worker } = browserSynth();

    const failed = synth.synthesize(0, "Real words", "doc", "kokoro-browser", "af_heart");
    const failedId = worker.lastRequestId();
    const skipped = synth.synthesize(1, "———", "doc", "kokoro-browser", "af_heart");
    worker.reply({ type: "skipped", requestId: worker.lastRequestId() });
    worker.reply({ type: "error", requestId: failedId, error: "Kernel failed" });

    expect(await failed).toEqual({ kind: "failed", error: "Kernel failed", recoverable: true });
    expect(await skipped).toEqual({ kind: "skipped" });
  });

  it("cancels what it was asked for", async () => {
    const { synth } = browserSynth();
    const request = synth.synthesize(0, "Real words", "doc", "kokoro-browser", "af_heart");
    synth.cancelAll();
    expect(await request).toEqual({ kind: "cancelled" });
  });

  it("fails every request once the worker itself fails", async () => {
    const { synth, worker } = browserSynth();
    const waiting = synth.synthesize(0, "Real words", "doc", "kokoro-browser", "af_heart");
    worker.onerror?.({ message: "Worker failed to load" } as ErrorEvent);

    const failure = { kind: "failed", error: "Worker failed to load", recoverable: true };
    expect(await waiting).toEqual(failure);
    expect(await synth.synthesize(1, "More words", "doc", "kokoro-browser", "af_heart")).toEqual(failure);
  });
});

describe("server synthesizer", () => {
  const AUDIO_BYTES = new ArrayBuffer(8);

  function serverSynth(fetchAudio: (url: string) => Promise<ArrayBuffer> = () => Promise.resolve(AUDIO_BYTES)) {
    return createServerSynthesizer({ sendWS: vi.fn(), checkWSConnected: () => true, fetchAudio });
  }

  function status(block_idx: number, rest: Partial<WSBlockStatusMessage>): WSBlockStatusMessage {
    return {
      type: "status", document_id: "doc", block_idx, status: "queued",
      model_slug: "kokoro", voice_slug: "am_fenrir", ...rest,
    };
  }

  const cached = (block_idx: number) => status(block_idx, { status: "cached", audio_url: `/audio/${block_idx}`, duration_ms: 1200 });

  it("delivers a re-request the audio of the block its cancelled request was waiting for", async () => {
    const synth = serverSynth();
    const earlier = synth.synthesize(1, "Block one", "doc", "kokoro", "am_fenrir");
    synth.cancelAll();
    const reRequest = synth.synthesize(1, "Block one", "doc", "kokoro", "am_fenrir");
    synth.onWSMessage(cached(1));

    expect(await earlier).toEqual({ kind: "cancelled" });
    expect(await reRequest).toMatchObject({ kind: "audio", audio: { rawAudio: AUDIO_BYTES, duration_ms: 1200 } });
  });

  it("leaves a re-request pending when the cancelled request's download lands", async () => {
    let finishDownload!: (bytes: ArrayBuffer) => void;
    const fetchAudio = vi.fn()
      .mockImplementationOnce(() => new Promise<ArrayBuffer>((resolve) => { finishDownload = resolve; }))
      .mockResolvedValue(AUDIO_BYTES);
    const synth = serverSynth(fetchAudio);

    const earlier = synth.synthesize(1, "Block one", "doc", "kokoro", "am_fenrir");
    synth.onWSMessage(cached(1));
    synth.cancelAll();
    const reRequest = synth.synthesize(1, "Block one", "doc", "kokoro", "am_fenrir");
    let reRequestSettled = false;
    reRequest.then(() => { reRequestSettled = true; });

    finishDownload(new ArrayBuffer(4));
    expect(await earlier).toEqual({ kind: "cancelled" });
    await new Promise((r) => setTimeout(r, 0));
    expect(reRequestSettled).toBe(false);

    synth.onWSMessage(cached(1));
    expect(await reRequest).toMatchObject({ kind: "audio", audio: { rawAudio: AUDIO_BYTES } });
  });

  it("gives each block its own outcome", async () => {
    const synth = serverSynth();
    const failed = synth.synthesize(0, "Real words", "doc", "kokoro", "am_fenrir");
    const skipped = synth.synthesize(1, "———", "doc", "kokoro", "am_fenrir");
    synth.onWSMessage(status(0, { status: "error", error: "Usage limit exceeded", recoverable: false }));
    synth.onWSMessage(status(1, { status: "skipped" }));

    expect(await failed).toEqual({ kind: "failed", error: "Usage limit exceeded", recoverable: false });
    expect(await skipped).toEqual({ kind: "skipped" });
  });

  it("fails a block the server never answers for", async () => {
    vi.useFakeTimers();
    const synth = serverSynth();
    const request = synth.synthesize(0, "Real words", "doc", "kokoro", "am_fenrir");
    await vi.runAllTimersAsync();
    expect(await request).toMatchObject({ kind: "failed", recoverable: true });
  });

  it("fails a block whose audio cannot be downloaded", async () => {
    const synth = serverSynth(() => Promise.reject(new Error("502")));
    const request = synth.synthesize(0, "Real words", "doc", "kokoro", "am_fenrir");
    synth.onWSMessage(cached(0));
    expect(await request).toMatchObject({ kind: "failed", recoverable: true });
  });
});
