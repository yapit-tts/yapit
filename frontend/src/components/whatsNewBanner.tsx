import { useSyncExternalStore } from "react";
import { Link, useLocation } from "react-router";
import { X } from "lucide-react";
import { useSidebar } from "@/components/ui/sidebar";
import { endBanner, subscribeNewsSeen, unendedBanner } from "@/lib/newsSeen";

/** The banner of the newest entry that has one, until the reader ends it, floating over the foot of the page so that nothing under it moves. */
export function WhatsNewBanner({ bottom, right = 0 }: { bottom: string; right?: string | number }) {
  const entry = useSyncExternalStore(subscribeNewsSeen, unendedBanner);
  const { state } = useLocation();
  const sidebar = useSidebar();
  if (!entry?.banner) return null;

  const { text, action, Drawing } = entry.banner;
  const to = entry.link?.to ?? "/whats-new";
  return (
    <aside
      aria-label="What's new"
      className="fixed z-40 flex justify-center px-4 pointer-events-none transition-[left,right] duration-200 ease-linear animate-in fade-in-0 motion-reduce:animate-none"
      style={{ bottom, left: sidebar.isMobile || sidebar.state === "collapsed" ? 0 : "var(--sidebar-width)", right }}
    >
      <div className="relative flex items-center gap-2 sm:gap-3 rounded-xl border border-border bg-background py-1 pl-[84px] sm:pl-[104px] pr-1 text-sm pointer-events-auto">
        <Drawing className="absolute bottom-0.5 left-1.5 w-[74px] sm:left-2 sm:w-[88px]" />
        <span className="min-w-0">{text}</span>
        <Link
          to={to}
          // The page underneath stays as it is, and it reads its state
          state={to.startsWith("?") ? state : undefined}
          onClick={endBanner}
          onAuxClick={(e) => { if (e.button === 1) endBanner(); }}
          className="shrink-0 rounded-md bg-primary px-3 py-1.5 font-medium text-primary-foreground transition-colors hover:bg-primary/90"
        >
          {action}
        </Link>
        <button
          onClick={endBanner}
          className="flex size-10 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
          aria-label="Dismiss"
        >
          <X className="h-4 w-4" />
        </button>
      </div>
    </aside>
  );
}
