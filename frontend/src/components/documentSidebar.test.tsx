import { beforeAll, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { SidebarProvider } from "@/components/ui/sidebar";
import { DocumentRow } from "./documentSidebar";

beforeAll(() => {
  Object.defineProperty(window, "matchMedia", {
    value: (query: string) => ({ matches: false, media: query, addEventListener: () => {}, removeEventListener: () => {} }),
  });
});

describe("DocumentRow delete", () => {
  it("deletes on the second click, not the first", () => {
    const onDelete = renderRow();
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    expect(onDelete).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Click again to delete" }));
    expect(onDelete).toHaveBeenCalledOnce();
  });

  it.each([
    ["the pointer leaves the row", () => fireEvent.mouseLeave(screen.getByRole("listitem"))],
    ["focus leaves the button", () => fireEvent.blur(screen.getByRole("button", { name: "Click again to delete" }))],
    ["a press lands elsewhere", () => fireEvent.pointerDown(document.body)],
  ])("disarms when %s", (_, leave) => {
    const onDelete = renderRow();
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    leave();
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    expect(onDelete).not.toHaveBeenCalled();
  });
});

function renderRow() {
  const onDelete = vi.fn();
  render(
    <MemoryRouter>
      <SidebarProvider>
        <ul>
          <DocumentRow
            doc={{ id: "doc", title: "A document", created: "2026-12-01T00:00:00Z", is_public: false }}
            isActive={false}
            justShared={false}
            onOpen={() => {}}
            onRename={() => {}}
            onShareToggle={() => {}}
            onDelete={onDelete}
          />
        </ul>
      </SidebarProvider>
    </MemoryRouter>,
  );
  return onDelete;
}
