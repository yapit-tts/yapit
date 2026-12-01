const IS_MAC = /Mac|iPhone|iPad/.test(navigator.userAgent);

/**
 * The page's keys and what each does. The shortcuts dialog and the Tips page list them; the chips that show while Alt
 * is held, and the tooltips, show the first key of each.
 */
export const SHORTCUTS = {
  playPause: { keys: ["Space"], action: "Play / pause" },
  nextBlock: { keys: ["j", "↓"], action: "Next block" },
  previousBlock: { keys: ["k", "↑"], action: "Previous block" },
  speedUp: { keys: ["l", "→"], action: "Speed up" },
  speedDown: { keys: ["h", "←"], action: "Speed down" },
  mute: { keys: ["m"], action: "Mute / unmute" },
  volumeUp: { keys: ["+", "="], action: "Volume up" },
  volumeDown: { keys: ["-"], action: "Volume down" },
  sidebar: { keys: ["s"], action: "Toggle sidebar" },
  outliner: { keys: ["o"], action: "Toggle outliner" },
  backToReading: { keys: ["r"], action: "Back to reading" },
  copyMarkdown: { keys: ["c"], action: "Copy markdown" },
  downloadMarkdown: { keys: ["d"], action: "Download markdown" },
  generateAudio: { keys: ["g"], action: "Generate in background" },
  shortcutsDialog: { keys: ["?"], action: "This dialog" },
  search: { keys: [IS_MAC ? "⌘K" : "Ctrl K"], action: "Search documents" },
} as const;

export type ShortcutId = keyof typeof SHORTCUTS;

/**
 * Whether a key press is the page's to act on: no Ctrl, Cmd or Alt held, so the browser's own combinations pass, and
 * no text field, editable title, dialog or menu holding focus.
 */
export function isPageShortcut(e: KeyboardEvent): boolean {
  if (e.ctrlKey || e.metaKey || e.altKey) return false;
  const el = e.target as HTMLElement;
  if (["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName) || el.isContentEditable) return false;
  return !el.closest('[role="dialog"], [role="menu"]');
}

/** Whether the key chips show after this key event: Alt pressed alone shows them, anything else hides them. */
function altHeldAfter(e: Pick<KeyboardEvent, "type" | "key" | "ctrlKey" | "metaKey" | "shiftKey">): boolean {
  return e.type === "keydown" && e.key === "Alt" && !e.ctrlKey && !e.metaKey && !e.shiftKey;
}

/** Marks the root `data-alt-held` while Alt alone is held, which is what shows the key chips. */
export function trackAltHeld(root: HTMLElement = document.documentElement) {
  const set = (held: boolean) => root.toggleAttribute("data-alt-held", held);
  const onKey = (e: KeyboardEvent) => {
    if (e.repeat && e.key === "Alt") return;
    set(altHeldAfter(e));
  };
  const clear = () => set(false);
  window.addEventListener("keydown", onKey);
  window.addEventListener("keyup", onKey);
  window.addEventListener("blur", clear);
  return () => {
    window.removeEventListener("keydown", onKey);
    window.removeEventListener("keyup", onKey);
    window.removeEventListener("blur", clear);
  };
}
