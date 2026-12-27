import { useEffect, useRef, useSyncExternalStore, type RefObject } from "react";
import { Link } from "react-router";
import { Sparkles, X } from "lucide-react";
import { Hint } from "@/components/hint";
import { SidebarMenuAction, SidebarMenuButton, SidebarMenuItem } from "@/components/ui/sidebar";
import { markNewsSeen, subscribeNewsSeen, unseenNews } from "@/lib/newsSeen";

interface WhatsNewRowProps {
  /** The button of the menu that What's new lives in once the news is seen. */
  menuButton: RefObject<HTMLButtonElement | null>;
  /** Called when the list was opened from here and the row has reached the menu. */
  onOpened: () => void;
}

/** The sidebar's row for news the reader has not seen. Once it is seen, here or anywhere else, the row flies into the menu. */
export function WhatsNewRow({ menuButton, onOpened }: WhatsNewRowProps) {
  const entry = useSyncExternalStore(subscribeNewsSeen, unseenNews);
  const row = useRef<HTMLLIElement>(null);
  const flight = useRef<Promise<void>>(Promise.resolve());

  useEffect(() => subscribeNewsSeen(() => {
    if (row.current && menuButton.current && !unseenNews()) flight.current = fly(row.current, menuButton.current);
  }), [menuButton]);

  if (!entry) return null;

  const open = () => {
    markNewsSeen();
    void flight.current.then(onOpened);
  };
  const putAway = () => {
    markNewsSeen();
    menuButton.current?.focus({ preventScroll: true });
  };

  return (
    <SidebarMenuItem ref={row}>
      <SidebarMenuButton asChild size="lg" className="group-hover/menu-item:bg-sidebar-accent">
        <Link to="/whats-new" onClick={open}>
          <Sparkles className="text-primary" />
          <span className="flex min-w-0 flex-col leading-snug">
            <span className="font-medium">What's new</span>
            <span className="truncate text-xs text-muted-foreground">{entry.title}</span>
          </span>
        </Link>
      </SidebarMenuButton>
      <Hint content="Put away">
        <SidebarMenuAction
          aria-label="Put What's new away"
          onClick={putAway}
          className="top-1/2! right-1 size-8 w-8 -translate-y-1/2 opacity-0 group-hover/menu-item:opacity-100 focus-visible:opacity-100 [@media(hover:none)]:opacity-100"
        >
          <X />
        </SidebarMenuAction>
      </Hint>
    </SidebarMenuItem>
  );
}

/** Sends a copy of the row to the button, so its place is free at once. Settles when the copy has arrived. */
async function fly(row: HTMLElement, button: HTMLElement): Promise<void> {
  if (document.hidden || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const [from, to] = [row.getBoundingClientRect(), button.getBoundingClientRect()];
  const copy = row.cloneNode(true) as HTMLElement;
  copy.inert = true;
  copy.ariaHidden = "true";
  copy.classList.add("rounded-md", "bg-sidebar-accent"); // it passes over the rows below
  Object.assign(copy.style, {
    position: "fixed",
    zIndex: "60",
    left: `${from.left}px`,
    top: `${from.top}px`,
    width: `${from.width}px`,
    height: `${from.height}px`,
    listStyle: "none",
    pointerEvents: "none",
    transformOrigin: "left center",
  });
  document.body.append(copy);
  const down = to.top + to.height / 2 - from.top - from.height / 2;
  const across = to.left - from.left;
  try {
    await copy.animate(
      [
        { transform: "none", opacity: 1, easing: "ease-in-out" },
        { transform: `translate(${across}px, ${down * 0.8}px) scale(0.85)`, opacity: 1, offset: 0.75, easing: "ease-out" },
        { transform: `translate(${across}px, ${down}px) scale(0.4)`, opacity: 0 },
      ],
      { duration: 700 },
    ).finished;
  } finally {
    copy.remove();
  }
  button.animate([{ backgroundColor: "var(--sidebar-accent)" }, { backgroundColor: "transparent" }], { duration: 900, easing: "ease-in" });
}
