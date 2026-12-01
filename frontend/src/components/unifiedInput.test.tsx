import { beforeEach, describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent, act } from "@testing-library/react";
import { AxiosError, AxiosHeaders } from "axios";
import { MemoryRouter } from "react-router";
import { UnifiedInput } from "./unifiedInput";

const api = {
  post: vi.fn<(url: string, body?: unknown) => Promise<unknown>>(() =>
    Promise.resolve({ data: { id: "doc", title: null, failed_pages: [] } }),
  ),
};
vi.mock("@/api", () => ({ useApi: () => ({ api, isAnonymous: false }) }));
vi.mock("@/hooks/useSubscription", () => ({ useSubscription: () => ({ tier: "free" }) }));
vi.mock("@/hooks/useSupportedFormats", () => ({
  useSupportedFormats: () => ({ formats: { "application/pdf": { free: true, ai: false, has_pages: true } }, accept: "" }),
}));
vi.mock("@/hooks/useUserPreferences", () => ({ useUserPreferences: () => ({ extractionPrompt: "" }) }));

beforeEach(() => {
  api.post.mockClear();
  vi.useRealTimers();
});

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

describe("UnifiedInput extraction polling", () => {
  it("stops polling and shows the error when the status endpoint refuses the poll", async () => {
    vi.useFakeTimers();
    api.post.mockImplementation((url) => {
      if (url === "/v1/documents/prepare/upload") return Promise.resolve({ data: preparedPdf });
      if (url === "/v1/documents/document") return Promise.resolve({ status: 202, data: { extraction_id: "x1" } });
      return Promise.reject(refused(404, "Extraction 'x1' not found"));
    });
    const { container } = render(
      <MemoryRouter>
        <UnifiedInput />
      </MemoryRouter>,
    );

    const fileInput = container.querySelector<HTMLInputElement>('input[type="file"]')!;
    await act(async () => {
      fireEvent.change(fileInput, { target: { files: [new File(["%PDF"], "long.pdf", { type: "application/pdf" })] } });
    });
    await act(() => vi.advanceTimersByTimeAsync(60_000));

    expect(statusPolls()).toEqual([[{ extraction_id: "x1" }]]);
    expect(screen.getByText("Extraction 'x1' not found")).toBeTruthy();
  });

  it("keeps polling through a server error", async () => {
    vi.useFakeTimers();
    api.post.mockImplementation((url) => {
      if (url === "/v1/documents/prepare/upload") return Promise.resolve({ data: preparedPdf });
      if (url === "/v1/documents/document") return Promise.resolve({ status: 202, data: { extraction_id: "x1" } });
      return Promise.reject(refused(503, "Service unavailable"));
    });
    const { container } = render(
      <MemoryRouter>
        <UnifiedInput />
      </MemoryRouter>,
    );

    const fileInput = container.querySelector<HTMLInputElement>('input[type="file"]')!;
    await act(async () => {
      fireEvent.change(fileInput, { target: { files: [new File(["%PDF"], "long.pdf", { type: "application/pdf" })] } });
    });
    await act(() => vi.advanceTimersByTimeAsync(10_000));

    expect(statusPolls().length).toBeGreaterThan(1);
    expect(screen.queryByText("Service unavailable")).toBeNull();
  });
});

const preparedPdf = {
  hash: "h",
  content_hash: "c",
  metadata: { content_type: "application/pdf", total_pages: 1, title: null, url: null, file_name: "long.pdf", file_size: 4 },
  endpoint: "document",
  credit_cost: "0",
  uncached_pages: [],
};

function refused(status: number, detail: string) {
  const config = { headers: new AxiosHeaders() };
  return new AxiosError(`Request failed with status code ${status}`, "ERR_BAD_RESPONSE", config, null, {
    status,
    statusText: "",
    headers: {},
    config,
    data: { detail },
  });
}

function statusPolls() {
  return api.post.mock.calls.filter(([url]) => url === "/v1/documents/extraction/status").map(([, body]) => [body]);
}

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
