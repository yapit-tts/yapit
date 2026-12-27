import { useSyncExternalStore } from "react";
import { Link, useLocation } from "react-router";
import { X } from "lucide-react";
import { useSidebar } from "@/components/ui/sidebar";
import { endBanner, subscribeNewsSeen, unendedBanner } from "@/lib/newsSeen";

/** A card on the start page for the newest entry that has a banner, until the reader ends it, floating over the foot of the page so that nothing under it moves. */
export function WhatsNewBanner() {
  const entry = useSyncExternalStore(subscribeNewsSeen, unendedBanner);
  const { pathname } = useLocation();
  const sidebar = useSidebar();
  if (pathname !== "/" || !entry?.banner) return null;

  const { text, picture } = entry.banner;
  return (
    <aside
      aria-label="What's new"
      className="fixed right-0 bottom-18 z-40 flex justify-center px-4 pointer-events-none transition-[left] duration-200 ease-linear animate-in fade-in-0 motion-reduce:animate-none lg:bottom-6 lg:justify-end lg:px-6 max-lg:[@media(max-height:30rem)]:bottom-2"
      style={{ left: sidebar.isMobile || sidebar.state === "collapsed" ? 0 : "var(--sidebar-width)" }}
    >
      <div className="relative w-full max-w-md overflow-hidden rounded-xl border border-border bg-card pointer-events-auto transition-colors hover:border-primary lg:max-w-80 max-lg:[@media(max-height:30rem)]:max-w-72">
        <Link
          to={entry.link?.to ?? "/whats-new"}
          onClick={endBanner}
          onAuxClick={(e) => { if (e.button === 1) endBanner(); }}
          className="flex items-center rounded-xl font-medium outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring lg:flex-col lg:items-stretch"
        >
          <img {...picture} alt="" className="h-auto w-[52%] shrink-0 lg:w-full max-lg:[@media(max-height:30rem)]:w-[36%]" />
          <span className="py-2.5 pl-4 pr-10">{text}</span>
        </Link>
        <button
          onClick={endBanner}
          className="absolute top-0.5 right-0.5 flex size-10 items-center justify-center rounded-lg text-muted-foreground transition-colors hover:bg-accent hover:text-foreground lg:top-auto lg:bottom-0.5"
          aria-label="Dismiss"
        >
          <X className="h-4 w-4" />
        </button>
      </div>
    </aside>
  );
}
