import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import SubscriptionPage from "./SubscriptionPage";

const api = { get: vi.fn() };
vi.mock("@/api", () => ({ useApi: () => ({ api, isAnonymous: false }) }));

const YEAR_ENDS = "2028-01-31T12:00:00+00:00";
const MONTH_ENDS = "2027-02-28T12:00:00+00:00";
const day = (moment: string) => new Date(moment).toLocaleDateString();

describe("the subscriber's plan", () => {
  it.each([
    ["Renews", null],
    ["Access until", YEAR_ENDS],
  ])("shows until when a yearly plan runs (%s) and when the month's quota starts again", async (runs, cancelAt) => {
    renderPage({ monthEnds: MONTH_ENDS, periodEnds: YEAR_ENDS, cancelAt });

    expect(await screen.findByText(`${runs} ${day(YEAR_ENDS)}`)).toBeInTheDocument();
    expect(screen.getByText(`Fresh quota on ${day(MONTH_ENDS)}`)).toBeInTheDocument();
    expect(screen.getByText("2M / 5M")).toBeInTheDocument();
  });

  it.each([
    ["the renewal brings it", { monthEnds: MONTH_ENDS, periodEnds: MONTH_ENDS }],
    ["access ends before", { monthEnds: MONTH_ENDS, periodEnds: YEAR_ENDS, cancelAt: "2027-02-10T12:00:00+00:00" }],
  ])("names no fresh quota when %s", async (_, dates) => {
    renderPage(dates);

    await screen.findByText("2M / 5M");
    expect(screen.queryByText(/Fresh quota/)).not.toBeInTheDocument();
  });
});

function renderPage({ monthEnds, periodEnds, cancelAt = null }: { monthEnds: string; periodEnds: string; cancelAt?: string | null }) {
  const summary = {
    plan: { tier: "basic", name: "Basic" },
    subscribed_tier: "basic",
    subscription: {
      status: "active",
      current_period_start: "2027-01-31T12:00:00+00:00",
      current_period_end: periodEnds,
      cancel_at_period_end: false,
      cancel_at: cancelAt,
      is_canceling: cancelAt !== null,
    },
    limits: { server_kokoro_characters: null, premium_voice_characters: 0, ocr_tokens: 5_000_000 },
    usage: { server_kokoro_characters: 0, premium_voice_characters: 0, ocr_tokens: 2_000_000 },
    period: { start: "2027-01-31T12:00:00+00:00", end: monthEnds },
    schedule_pending: false,
  };
  api.get.mockImplementation((path: string) => Promise.resolve({ data: path.endsWith("/plans") ? [] : summary }));
  render(
    <MemoryRouter>
      <SubscriptionPage />
    </MemoryRouter>,
  );
}
