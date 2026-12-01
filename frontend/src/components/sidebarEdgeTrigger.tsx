import { useRef, useCallback, useEffect, useState } from "react";
import { KeyChip } from "@/components/hint";
import { useLocation } from "react-router";
import { useSidebar } from "@/components/ui/sidebar";
import { useIsMobile } from "@/hooks/use-mobile";

const EDGE_WIDTH = 60; // Trigger zone width (px)
const SWIPE_THRESHOLD = 50; // Mobile swipe distance to trigger (px)
const REVEAL_DELAY = 150; // ms cursor must stay in zone before reveal
const MOBILE_EDGE_INSET = 20; // Mobile: inset from edge to avoid browser back gesture
const SIDEBAR_WIDTH = "16rem"; // Must match shadcn sidebar default width

export function SidebarEdgeTrigger() {
  const { toggleSidebar, open } = useSidebar();
  const isMobile = useIsMobile();
  const location = useLocation();
  const isPlaybackPage = location.pathname.startsWith("/listen/");
  const [revealed, setRevealed] = useState(false);
  const revealTimeoutRef = useRef<number | null>(null);

  // Track cursor entering/leaving edge zone
  const handleMouseMove = useCallback((e: MouseEvent) => {
    const inZone = e.clientX <= EDGE_WIDTH;

    if (inZone && !revealed && revealTimeoutRef.current === null) {
      // Start reveal timer
      revealTimeoutRef.current = window.setTimeout(() => {
        setRevealed(true);
        revealTimeoutRef.current = null;
      }, REVEAL_DELAY);
    } else if (!inZone) {
      // Cancel pending reveal
      if (revealTimeoutRef.current !== null) {
        clearTimeout(revealTimeoutRef.current);
        revealTimeoutRef.current = null;
      }
      // Hide if revealed
      if (revealed) {
        setRevealed(false);
      }
    }
  }, [revealed]);

  const handleMouseLeave = useCallback(() => {
    if (revealTimeoutRef.current !== null) {
      clearTimeout(revealTimeoutRef.current);
      revealTimeoutRef.current = null;
    }
    setRevealed(false);
  }, []);

  useEffect(() => {
    if (isMobile || open) {
      // Clean up when switching to mobile or opening sidebar
      setRevealed(false);
      if (revealTimeoutRef.current !== null) {
        clearTimeout(revealTimeoutRef.current);
        revealTimeoutRef.current = null;
      }
      return;
    }

    document.addEventListener("mousemove", handleMouseMove);
    document.addEventListener("mouseleave", handleMouseLeave);

    return () => {
      document.removeEventListener("mousemove", handleMouseMove);
      document.removeEventListener("mouseleave", handleMouseLeave);
      if (revealTimeoutRef.current !== null) {
        clearTimeout(revealTimeoutRef.current);
        revealTimeoutRef.current = null;
      }
    };
  }, [isMobile, open, handleMouseMove, handleMouseLeave]);

  // Mobile swipe tracking
  const touchStartX = useRef<number | null>(null);
  const touchStartY = useRef<number | null>(null);

  const handleTouchStart = useCallback((e: TouchEvent) => {
    const touch = e.touches[0];
    // Inset from edge to avoid triggering browser back gesture
    const inSwipeZone = touch.clientX >= MOBILE_EDGE_INSET &&
                        touch.clientX <= MOBILE_EDGE_INSET + EDGE_WIDTH;
    if (inSwipeZone) {
      touchStartX.current = touch.clientX;
      touchStartY.current = touch.clientY;
    }
  }, []);

  const handleTouchMove = useCallback((e: TouchEvent) => {
    if (touchStartX.current === null || touchStartY.current === null) return;

    const touch = e.touches[0];
    const deltaX = touch.clientX - touchStartX.current;
    const deltaY = Math.abs(touch.clientY - touchStartY.current);

    if (deltaX > SWIPE_THRESHOLD && deltaX > deltaY * 2) {
      toggleSidebar();
      touchStartX.current = null;
      touchStartY.current = null;
    }
  }, [toggleSidebar]);

  const handleTouchEnd = useCallback(() => {
    touchStartX.current = null;
    touchStartY.current = null;
  }, []);

  useEffect(() => {
    if (!isMobile) return;

    document.addEventListener("touchstart", handleTouchStart, { passive: true });
    document.addEventListener("touchmove", handleTouchMove, { passive: true });
    document.addEventListener("touchend", handleTouchEnd, { passive: true });

    return () => {
      document.removeEventListener("touchstart", handleTouchStart);
      document.removeEventListener("touchmove", handleTouchMove);
      document.removeEventListener("touchend", handleTouchEnd);
    };
  }, [isMobile, handleTouchStart, handleTouchMove, handleTouchEnd]);

  // Mobile on playback page: no floating button (playbar has it), swipe gesture still active
  // Mobile elsewhere (dashboard etc.): show always-visible edge button like desktop
  if (isMobile) {
    if (isPlaybackPage) return null;

    return (
      <button
        onClick={toggleSidebar}
        className="fixed left-0 bottom-[25vh] z-20
          w-8 h-20 flex items-center justify-center
          rounded-r-xl
          bg-background/70 backdrop-blur-md border-y border-r border-border shadow-lg
          active:bg-muted/80 transition-colors"
        aria-label="Open sidebar"
      >
        <span className="text-muted-foreground text-2xl font-extralight">›</span>
      </button>
    );
  }

  // Desktop: single button that transitions between closed/open positions
  // When closed: at left edge, fades in on hover
  // When open: slides to sidebar edge with sidebar
  const isVisible = open || revealed;

  return (
    <>
      {/* Invisible trigger zone when closed */}
      {!open && (
        <div
          className="fixed left-0 top-0 h-full z-20"
          style={{ width: `${EDGE_WIDTH}px` }}
        />
      )}

      <button
        onClick={toggleSidebar}
        className={`fixed top-1/2 -translate-y-1/2
          w-8 h-20 flex items-center justify-center
          rounded-r-xl
          transition-all duration-200 ease-out
          focus:outline-none focus-visible:ring-2 focus-visible:ring-ring
          ${open
            ? "z-[9] bg-sidebar border border-border hover:bg-muted/80"
            : `z-20 bg-background/70 backdrop-blur-md border-y border-r border-border shadow-lg hover:bg-muted/80
               ${isVisible ? "opacity-100 translate-x-0" : "opacity-0 -translate-x-4 pointer-events-none keys-shown:opacity-100 keys-shown:translate-x-0"}`
          }`}
        style={{
          left: open ? `calc(${SIDEBAR_WIDTH} - 4px)` : 0,
        }}
        aria-label={open ? "Close sidebar" : "Open sidebar"}
      >
        <span className="text-muted-foreground text-2xl font-extralight">‹</span>
        <KeyChip shortcut="sidebar" className="-top-3 left-1" />
      </button>
    </>
  );
}
