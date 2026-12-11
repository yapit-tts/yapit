import { beforeEach, describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent, act } from "@testing-library/react";
import { AxiosError, AxiosHeaders } from "axios";
import { MemoryRouter } from "react-router";
import { UnifiedInput } from "./unifiedInput";

const api = { post: vi.fn<(url: string, body?: unknown) => Promise<unknown>>() };
vi.mock("@/api", () => ({ useApi: () => ({ api, isAnonymous: false }) }));
vi.mock("@/hooks/useSubscription", () => ({ useSubscription: () => ({ tier: "free" }) }));
vi.mock("@/hooks/useSupportedFormats", () => ({
  useSupportedFormats: () => ({ formats: { "application/pdf": { free: true, ai: false, has_pages: true } }, accept: "" }),
}));
vi.mock("@/hooks/useUserPreferences", () => ({ useUserPreferences: () => ({ extractionPrompt: "" }) }));

beforeEach(() => {
  api.post.mockReset();
  api.post.mockResolvedValue({ data: { id: "doc", title: null, failed_pages: [] } });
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
  it.each([422, 404, 400])("stops polling and shows the error when the status endpoint refuses the poll with %i", async (status) => {
    await uploadPdfWhileStatusFails(refused(status, "Extraction 'x1' not found"));

    expect(statusPolls()).toEqual([{ extraction_id: "x1" }]);
    expect(screen.getByText("Extraction 'x1' not found")).toBeTruthy();
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).disabled).toBe(false);
  });

  it.each([
    ["a server error", refused(503, "Service unavailable")],
    ["too many requests", refused(429, "Rate limit exceeded")],
    ["a network error", new AxiosError<{ detail: string }>("Network Error", "ERR_NETWORK")],
  ])("keeps polling through %s", async (_, error) => {
    await uploadPdfWhileStatusFails(error);

    expect(statusPolls().length).toBeGreaterThan(1);
    expect(screen.queryByText(error.response?.data.detail ?? error.message)).toBeNull();
  });
});

async function uploadPdfWhileStatusFails(error: AxiosError<{ detail: string }>) {
  vi.useFakeTimers();
  api.post.mockImplementation((url) => {
    if (url === "/v1/documents/prepare/upload") return Promise.resolve({ data: preparedPdf });
    if (url === "/v1/documents/document") return Promise.resolve({ status: 202, data: { extraction_id: "x1" } });
    return Promise.reject(error);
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
}

const preparedPdf = {
  hash: "h",
  content_hash: "c",
  metadata: { content_type: "application/pdf", total_pages: 1, title: null, url: null, file_name: "long.pdf", file_size: 4 },
  endpoint: "document",
  credit_cost: "0",
  uncached_pages: [],
};

function refused(status: number, detail: string): AxiosError<{ detail: string }> {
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
  return api.post.mock.calls.filter(([url]) => url === "/v1/documents/extraction/status").map(([, body]) => body);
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
