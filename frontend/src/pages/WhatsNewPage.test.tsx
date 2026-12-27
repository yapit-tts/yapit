import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, expect, it, vi } from "vitest";
import WhatsNewPage from "./WhatsNewPage";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it.each([
  ["plays by itself", false, 1],
  ["stands still for a reader who wants less motion", true, 0],
])("the film %s", (_, reduced, starts) => {
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: reduced && query === "(prefers-reduced-motion: reduce)" }));
  const play = vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
  render(<MemoryRouter><WhatsNewPage /></MemoryRouter>);
  expect(play).toHaveBeenCalledTimes(starts);
  expect(screen.getByLabelText(/Claude Code/)).not.toHaveAttribute("autoplay");
});
