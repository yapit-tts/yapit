import * as TooltipPrimitive from "@radix-ui/react-tooltip";
import { SHORTCUTS, type ShortcutId } from "@/lib/keyboardShortcuts";
import { cn } from "@/lib/utils";

/** The house overlay: the page's own ground, a hairline, no shadow. */
export const overlayClass = "z-50 max-w-72 rounded-md border bg-background px-3 py-2 text-sm text-foreground data-[state=delayed-open]:animate-in data-[state=delayed-open]:fade-in-0 data-[state=instant-open]:animate-in data-[state=instant-open]:fade-in-0 data-[state=open]:animate-in data-[state=open]:fade-in-0";

interface HintProps {
  content: React.ReactNode;
  children: React.ReactNode;
  align?: "start" | "center" | "end";
  /** Holds the tooltip open, for a state the click that caused it would otherwise close the tooltip on. */
  open?: boolean;
}

/**
 * The house tooltip: an overlay that opens below the element it wraps after half a second of hover, and at once on
 * keyboard focus. That element is the trigger itself, so a disabled button needs a span around it, which still gets
 * the pointer. Focus that is not keyboard focus (a dialog focusing its first control after a click) leaves it shut.
 */
export function Hint({ content, children, align = "center", open }: HintProps) {
  return (
    <TooltipPrimitive.Provider delayDuration={500}>
      <TooltipPrimitive.Root open={open}>
        <TooltipPrimitive.Trigger asChild onFocus={skipUnlessKeyboardFocus}>{children}</TooltipPrimitive.Trigger>
        <TooltipPrimitive.Portal>
          <TooltipPrimitive.Content align={align} sideOffset={6} collisionPadding={8} className={`${overlayClass} flex flex-col gap-1.5`}>
            {content}
          </TooltipPrimitive.Content>
        </TooltipPrimitive.Portal>
      </TooltipPrimitive.Root>
    </TooltipPrimitive.Provider>
  );
}

function skipUnlessKeyboardFocus(e: React.FocusEvent) {
  if (!(e.target as HTMLElement).matches(":focus-visible")) e.preventDefault();
}

/** A tooltip's line naming an action, with its key at the right in a mono chip, as the shortcuts dialog shows keys. */
export function ActionLine({ action, shortcut }: { action?: React.ReactNode; shortcut: ShortcutId }) {
  return (
    <span className="flex items-center justify-between gap-4">
      <span className="font-medium">{action ?? SHORTCUTS[shortcut].action}</span>
      <kbd className={keyClass}>{SHORTCUTS[shortcut].keys[0]}</kbd>
    </span>
  );
}

/**
 * The keys of one or more shortcuts in a mono chip that overlays its control's surroundings while the keys are shown
 * (`trackKeysShown`), and is hidden otherwise. Its control is the nearest positioned ancestor; `className` places the chip against it.
 */
export function KeyChip({ shortcut, className = "-top-2 -right-2" }: { shortcut: ShortcutId | ShortcutId[]; className?: string }) {
  const keys = [shortcut].flat().map(id => SHORTCUTS[id].keys[0]).join(" ");
  return (
    <kbd aria-hidden className={cn("pointer-events-none absolute z-50 invisible keys-shown:visible whitespace-nowrap border", keyClass, className)}>
      {keys}
    </kbd>
  );
}

export const keyClass = "font-mono text-xs bg-muted px-1.5 py-0.5 rounded text-foreground";
