import { beforeEach, describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { UnifiedInput } from "./unifiedInput";

const api = { post: vi.fn(() => Promise.resolve({ data: { id: "doc", title: null, failed_pages: [] } })) };
vi.mock("@/api", () => ({ useApi: () => ({ api, isAnonymous: false }) }));
vi.mock("@/hooks/useSubscription", () => ({ useSubscription: () => ({ tier: "free" }) }));
vi.mock("@/hooks/useSupportedFormats", () => ({ useSupportedFormats: () => ({ formats: {}, accept: "" }) }));
vi.mock("@/hooks/useUserPreferences", () => ({ useUserPreferences: () => ({ extractionPrompt: "" }) }));

beforeEach(() => api.post.mockClear());

describe("UnifiedInput", () => {
  it.each([
    ["Ctrl", { ctrlKey: true }],
    ["Cmd", { metaKey: true }],
  ])("submits typed text on %s+Enter", (_, modifier) => {
    const textbox = renderInput("some text to read");

    fireEvent.keyDown(textbox, { key: "Enter", ...modifier });

    expect(api.post).toHaveBeenCalledWith("/v1/documents/text", { content: "some text to read", title: undefined });
  });

  it("keeps a plain Enter as a newline", () => {
    const textbox = renderInput("some text to read");

    fireEvent.keyDown(textbox, { key: "Enter" });

    expect(api.post).not.toHaveBeenCalled();
  });

  it("leaves a URL to its own fetch on Ctrl+Enter", () => {
    const textbox = renderInput("https://example.com/article");

    fireEvent.keyDown(textbox, { key: "Enter", ctrlKey: true });

    expect(api.post).not.toHaveBeenCalledWith("/v1/documents/text", expect.anything());
  });
});

function renderInput(text: string) {
  render(
    <MemoryRouter>
      <UnifiedInput />
    </MemoryRouter>,
  );
  const textbox = screen.getByRole("textbox");
  fireEvent.change(textbox, { target: { value: text } });
  return textbox;
}
