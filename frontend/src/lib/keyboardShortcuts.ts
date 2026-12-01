export const IS_MAC = /Mac|iPhone|iPad/.test(navigator.userAgent);

/** The page's keys and what each does; a control's chip and tooltip show its first key. */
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

/**
 * Marks the root `data-keys-shown`, which is what shows the key chips, while Alt alone is held, and once Ctrl alone (Cmd
 * on a Mac) has been held for 400 ms. Any other key, a pointer press, a release or the window losing focus clears it.
 * Alt shows them at once; Ctrl waits so that a quick Ctrl+C never flashes them, and stands in because Firefox toggles
 * its menu bar on Alt's release whatever the page does (bugzilla 1335347, 1568130). Returns the function that stops it.
 */
export function trackKeysShown(holdKey: "Control" | "Meta" = IS_MAC ? "Meta" : "Control") {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const set = (shown: boolean) => {
    clearTimeout(timer);
    document.documentElement.toggleAttribute("data-keys-shown", shown);
  };
  const onKeyDown = (e: KeyboardEvent) => {
    if (e.repeat && (e.key === "Alt" || e.key === holdKey)) return;
    const others = [e.ctrlKey && e.key !== "Control", e.metaKey && e.key !== "Meta", e.altKey && e.key !== "Alt", e.shiftKey];
    const alone = !others.some(Boolean);
    set(alone && e.key === "Alt");
    if (alone && e.key === holdKey) timer = setTimeout(() => set(true), 400);
  };
  const clear = () => set(false);
  window.addEventListener("keydown", onKeyDown);
  window.addEventListener("keyup", clear);
  window.addEventListener("pointerdown", clear, true);
  window.addEventListener("blur", clear);
  return () => {
    clear();
    window.removeEventListener("keydown", onKeyDown);
    window.removeEventListener("keyup", clear);
    window.removeEventListener("pointerdown", clear, true);
    window.removeEventListener("blur", clear);
  };
}
