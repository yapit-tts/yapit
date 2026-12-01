import type { AudioBufferData } from "./playbackEngine";

/** How one synthesis request ended. */
export type SynthesisOutcome =
  | { kind: "audio"; audio: AudioBufferData }
  /** The block has nothing to voice. */
  | { kind: "skipped" }
  /** `recoverable: false` means no later block will synthesize either (a usage limit). */
  | { kind: "failed"; error: string; recoverable: boolean }
  /** Cancelled by `cancelAll`; says nothing about the block. */
  | { kind: "cancelled" };

export interface Synthesizer {
  synthesize(
    blockIdx: number,
    text: string,
    documentId: string,
    model: string,
    voice: string,
  ): Promise<SynthesisOutcome>;

  cancelAll(): void;

  /** Server synthesizer: hint for priority ordering */
  onCursorMove?(documentId: string, cursor: number): void;

  destroy(): void;
}
