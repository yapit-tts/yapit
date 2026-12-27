import { useSyncExternalStore } from "react";
import { Link, useLocation } from "react-router";
import { X } from "lucide-react";
import { useSidebar } from "@/components/ui/sidebar";
import { markNewsSeen, subscribeNewsSeen, unseenNews } from "@/lib/newsSeen";

/** The newest entry a reader has not seen, floating over the foot of the page so that nothing under it moves. */
export function WhatsNewBanner({ bottom, right = 0 }: { bottom: string; right?: string | number }) {
  const entry = useSyncExternalStore(subscribeNewsSeen, unseenNews);
  const { state } = useLocation();
  const sidebar = useSidebar();
  if (!entry) return null;

  const link = entry.link ?? { label: "Read more", to: "/whats-new" };
  return (
    <aside
      aria-label="What's new"
      className="fixed z-40 flex justify-center px-4 pointer-events-none transition-[left,right] duration-200 ease-linear animate-in fade-in-0 motion-reduce:animate-none"
      style={{ bottom, left: sidebar.isMobile || sidebar.state === "collapsed" ? 0 : "var(--sidebar-width)", right }}
    >
      <div className="flex items-center gap-2 sm:gap-3 rounded-lg border border-border bg-background py-1 pl-3 sm:pl-4 pr-1 text-sm pointer-events-auto">
        <span className="min-w-0">
          <span className="text-muted-foreground">New:</span> {entry.title}
        </span>
        <Link
          to={link.to}
          // The page underneath stays as it is, and it reads its state
          state={link.to.startsWith("?") ? state : undefined}
          onClick={markNewsSeen}
          onAuxClick={(e) => { if (e.button === 1) markNewsSeen(); }}
          className="shrink-0 py-2 font-medium text-primary hover:underline"
        >
          {link.label}
        </Link>
        <button
          onClick={markNewsSeen}
          className="flex size-10 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
          aria-label="Dismiss"
        >
          <X className="h-4 w-4" />
        </button>
      </div>
    </aside>
  );
}
