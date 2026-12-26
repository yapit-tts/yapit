import { beforeAll, describe, it, expect, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { AudioContent, BlockErrorBoundary, StructuredDocumentView } from "./structuredDocument";
import type { InlineContent, AudioChunk } from "./structuredDocument";
import { SettingsProvider } from "@/hooks/useSettings";

beforeAll(() => {
  Object.defineProperty(window, "matchMedia", {
    value: (query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    }),
  });
});

function renderWithSettings(ui: React.ReactElement) {
  return render(<SettingsProvider>{ui}</SettingsProvider>);
}

// --- Helpers ---

function makeChunk(idx: number, text: string, ast?: InlineContent[]): AudioChunk {
  return {
    text,
    audio_block_idx: idx,
    ast: ast ?? [{ type: "text", content: text }],
  };
}

// --- AudioContent ---

describe("AudioContent", () => {
  it("renders block ast when no audio chunks", () => {
    const ast: InlineContent[] = [{ type: "text", content: "display only" }];
    const { container } = renderWithSettings(<AudioContent ast={ast} audioChunks={[]} />);
    expect(container.textContent).toBe("display only");
  });

  it("renders chunk ast for single chunk", () => {
    const chunk = makeChunk(0, "hello");
    const { container } = renderWithSettings(<AudioContent audioChunks={[chunk]} />);
    expect(container.textContent).toBe("hello");
  });

  it("falls back to block ast when single chunk has no ast", () => {
    const chunk: AudioChunk = { text: "hello", audio_block_idx: 0 };
    const ast: InlineContent[] = [{ type: "text", content: "from block" }];
    const { container } = renderWithSettings(<AudioContent ast={ast} audioChunks={[chunk]} />);
    expect(container.textContent).toBe("from block");
  });

  it("renders multi-chunk with data-audio-idx spans", () => {
    const chunks = [
      makeChunk(5, "first"),
      makeChunk(6, "second"),
      makeChunk(7, "third"),
    ];
    const { container } = renderWithSettings(<AudioContent audioChunks={chunks} />);

    const spans = container.querySelectorAll("[data-audio-idx]");
    expect(spans).toHaveLength(3);
    expect(spans[0].getAttribute("data-audio-idx")).toBe("5");
    expect(spans[1].getAttribute("data-audio-idx")).toBe("6");
    expect(spans[2].getAttribute("data-audio-idx")).toBe("7");
    expect(spans[0].textContent).toBe("first");
    expect(spans[1].textContent).toBe("second");
    expect(spans[2].textContent).toBe("third");
  });

  it("renders nothing when no chunks and no ast", () => {
    const { container } = renderWithSettings(<AudioContent audioChunks={[]} />);
    expect(container.innerHTML).toBe("");
  });

  it("renders empty spans when multi-chunk has missing ast", () => {
    const chunks: AudioChunk[] = [
      { text: "a", audio_block_idx: 0 },
      { text: "b", audio_block_idx: 1 },
    ];
    const { container } = renderWithSettings(<AudioContent audioChunks={chunks} />);
    const spans = container.querySelectorAll("[data-audio-idx]");
    expect(spans).toHaveLength(2);
    // Spans exist but have no content (graceful degradation)
    expect(spans[0].textContent).toBe("");
    expect(spans[1].textContent).toBe("");
  });

  it("renders formatted content in chunks", () => {
    const chunks = [
      makeChunk(0, "bold", [
        { type: "strong", content: [{ type: "text", content: "bold" }] },
      ]),
    ];
    const { container } = renderWithSettings(<AudioContent audioChunks={chunks} />);
    expect(container.querySelector("strong")?.textContent).toBe("bold");
  });
});

// --- Lists ---

describe("a list item with a list under it", () => {
  it("shows an equation that is all it says itself", () => {
    const inner: InlineContent = { type: "list", ordered: false, items: [[{ type: "text", content: "inner" }]] };
    const item = { ast: [{ type: "math_inline", content: "x" }, inner], audio_chunks: [makeChunk(0, "inner", [inner])] };
    const block = { type: "list", id: "b0", ordered: false, items: [item], audio_chunks: [] };

    const { container } = renderWithSettings(
      <StructuredDocumentView structuredContent={JSON.stringify({ version: "1.0", blocks: [block] })} />,
    );

    expect(container.querySelector("li > .math-inline .katex")).toBeInTheDocument();
    expect(container.querySelector("li li")?.textContent).toBe("inner");
  });

  it("shows an equation beside its spoken text, outside what is highlighted", () => {
    const inner: InlineContent = { type: "list", ordered: false, items: [[{ type: "text", content: "inner" }]] };
    const x: InlineContent = { type: "math_inline", content: "x" };
    const y: InlineContent = { type: "math_inline", content: "y" };
    const said: InlineContent = { type: "text", content: "Said." };
    const chunks = [{ ...makeChunk(0, "Said."), silent_before: [x], silent_after: [y] }, makeChunk(1, "inner", [inner])];
    const block = {
      type: "list", id: "b0", ordered: false, audio_chunks: [],
      items: [{ ast: [x, said, y, inner], audio_chunks: chunks }],
    };

    const { container } = renderWithSettings(
      <StructuredDocumentView structuredContent={JSON.stringify({ version: "1.0", blocks: [block] })} />,
    );

    const highlighted = container.querySelector('[data-audio-idx="0"]')!;
    expect(highlighted.textContent).toBe("Said.");
    expect(highlighted.previousElementSibling?.querySelector("annotation")?.textContent).toBe("x");
    expect(highlighted.nextElementSibling?.querySelector("annotation")?.textContent).toBe("y");
  });

  it("shows an equation beside the rest of an image's long description", () => {
    const inner: InlineContent = { type: "list", ordered: false, items: [[{ type: "text", content: "inner" }]] };
    const image: InlineContent = { type: "inline_image", src: "a.png", alt: "A cat. On a mat." };
    const x: InlineContent = { type: "math_inline", content: "x" };
    const chunks = [
      makeChunk(0, "A cat.", [image]),
      { ...makeChunk(1, "On a mat.", []), silent_after: [x] },
      makeChunk(2, "inner", [inner]),
    ];
    const block = { type: "list", id: "b0", ordered: false, audio_chunks: [], items: [{ ast: [image, x, inner], audio_chunks: chunks }] };

    const { container } = renderWithSettings(
      <StructuredDocumentView structuredContent={JSON.stringify({ version: "1.0", blocks: [block] })} />,
    );

    expect(container.querySelector("li > .math-inline annotation")?.textContent).toBe("x");
  });
});

// --- BlockErrorBoundary ---

function ThrowingComponent(): React.ReactNode {
  throw new Error("test error");
}

describe("BlockErrorBoundary", () => {
  it("renders children normally", () => {
    render(
      <BlockErrorBoundary>
        <p>safe content</p>
      </BlockErrorBoundary>,
    );
    expect(screen.getByText("safe content")).toBeInTheDocument();
  });

  it("shows fallback when child throws", () => {
    // Suppress React error boundary console.error
    const spy = vi.spyOn(console, "error").mockImplementation(() => {});
    render(
      <BlockErrorBoundary>
        <ThrowingComponent />
      </BlockErrorBoundary>,
    );
    expect(screen.getByText("Content failed to render")).toBeInTheDocument();
    spy.mockRestore();
  });
});
