import { useEffect, useId, useRef, useState } from "react";
import { Link } from "react-router";
import { Check, Copy, Monitor, Moon, Sun } from "lucide-react";
import { useApi } from "@/api";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { SettingRow } from "@/components/settingRow";
import { useAccountScheme } from "@/hooks/useAccountScheme";
import { useIsDark, useSettings, type DarkTheme, type Theme } from "@/hooks/useSettings";
import { readScheme, type Scheme, type SchemeReading } from "@/lib/scheme";
import { SCHEME_PROMPT } from "@/lib/schemePrompt";
import { cn } from "@/lib/utils";

interface Swatch {
  label: string;
  bg: string;
  text: string;
  accent: string;
}

const LIGHT: Swatch = {
  label: "Light",
  bg: "oklch(0.96 0.0267 97.61)",
  text: "oklch(0.35 0.0355 43.21)",
  accent: "oklch(0.55 0.1 133.7)",
};

const DARK_SWATCHES: ({ value: DarkTheme } & Swatch)[] = [
  { value: "default", label: "Charcoal", bg: "oklch(0.13 0.006 70)", text: "oklch(0.9 0.02 80)", accent: "oklch(0.63 0.11 140)" },
  { value: "dusk", label: "Dusk", bg: "oklch(0.12 0.016 305)", text: "oklch(0.9 0.02 80)", accent: "oklch(0.68 0.15 145)" },
  { value: "lavender", label: "Lavender", bg: "oklch(0.243 0.030 283.9)", text: "oklch(0.9 0.02 80)", accent: "oklch(0.858 0.109 142.8)" },
];

const THEMES = [
  { value: "light", icon: Sun, label: "Light" },
  { value: "dark", icon: Moon, label: "Dark" },
  { value: "system", icon: Monitor, label: "System" },
] as const satisfies { value: Theme; icon: typeof Sun; label: string }[];

export function AppearanceSettings({ label, atCustomScheme = false }: { label: string; atCustomScheme?: boolean }) {
  const { settings, setSettings, isPreviewing } = useSettings();
  const isDark = useIsDark();
  const { customScheme } = settings;
  const custom = customScheme?.mode === (isDark ? "dark" : "light") ? customScheme : null;
  const wearsCustom = custom !== null && settings.wearCustom;

  return (
    <>
      <SettingRow label={label} description="Light, dark, or match your system">
        <div className="flex gap-1">
          {THEMES.map(({ value, icon: Icon, label }) => (
            <button
              key={value}
              onClick={() => setSettings({ theme: value })}
              aria-pressed={settings.theme === value}
              className={cn(
                "px-2 py-1 text-xs rounded transition-colors flex items-center gap-1",
                settings.theme === value
                  ? "bg-primary text-primary-foreground"
                  : "bg-muted hover:bg-muted/80 text-muted-foreground"
              )}
            >
              <Icon className="h-3 w-3" />
              {label}
            </button>
          ))}
        </div>
      </SettingRow>

      {(isDark || custom) && (
        <SettingRow label={isDark ? "Dark theme" : "Light theme"}>
          <div className="flex max-w-[85%] shrink-0 flex-wrap justify-end gap-1.5">
            {isDark ? (
              DARK_SWATCHES.map(({ value, ...swatch }) => (
                <SwatchButton
                  key={value}
                  swatch={swatch}
                  worn={!isPreviewing && !wearsCustom && settings.darkTheme === value}
                  onClick={() => setSettings({ darkTheme: value, wearCustom: false })}
                />
              ))
            ) : (
              <SwatchButton swatch={LIGHT} worn={!isPreviewing && !wearsCustom} onClick={() => setSettings({ wearCustom: false })} />
            )}
            {custom && (
              <SwatchButton
                swatch={{
                  label: "Custom",
                  bg: custom.colours.background,
                  text: custom.colours.text,
                  accent: custom.colours.primary,
                }}
                worn={!isPreviewing && wearsCustom}
                onClick={() => setSettings({ wearCustom: true })}
              />
            )}
          </div>
        </SettingRow>
      )}

      <CustomScheme arrivedHere={atCustomScheme} />
    </>
  );
}

function SwatchButton({ swatch, worn, onClick }: { swatch: Swatch; worn: boolean; onClick: () => void }) {
  return (
    <button
      onClick={onClick}
      aria-pressed={worn}
      className={cn(
        "relative flex items-center gap-1.5 px-2 py-1 text-xs rounded transition-colors",
        worn ? "ring-1 ring-primary" : "opacity-70 hover:opacity-100"
      )}
      style={{ backgroundColor: swatch.bg, color: swatch.text }}
    >
      <span className="w-2 h-2 rounded-full shrink-0" style={{ backgroundColor: swatch.accent }} />
      {swatch.label}
    </button>
  );
}

/** `arrivedHere` is for a reader sent to this setting: it starts open, in sight and focused. */
function CustomScheme({ arrivedHere }: { arrivedHere: boolean }) {
  const { settings, previewScheme } = useSettings();
  const { isAnonymous } = useApi();
  const accountScheme = useAccountScheme();
  const { setBoxOpen } = accountScheme;
  const [isOpen, setIsOpen] = useState(arrivedHere);
  const [reading, setReading] = useState<SchemeReading | null>(null);
  const toggleRef = useRef<HTMLButtonElement>(null);
  const boxRef = useRef<HTMLDivElement>(null);
  const boxId = useId();
  const reportId = useId();

  useEffect(() => () => previewScheme(null), [previewScheme]);

  useEffect(() => {
    if (!arrivedHere) return;
    toggleRef.current?.scrollIntoView({ block: "start" });
    boxRef.current?.querySelector("button")?.focus({ preventScroll: true });
  }, [arrivedHere]);

  useEffect(() => {
    setBoxOpen(isOpen);
    return () => setBoxOpen(false);
  }, [isOpen, setBoxOpen]);

  const read = (text: string) => {
    const next = text.trim() ? readScheme(text) : null;
    setReading(next);
    previewScheme(next?.scheme ?? null);
  };

  const close = () => {
    setIsOpen(false);
    setReading(null);
    previewScheme(null);
    toggleRef.current?.focus();
  };

  const keep = (scheme: Scheme) => {
    accountScheme.keep(scheme);
    accountScheme.expectScheme();
    close();
  };

  const scheme = reading?.scheme;
  const report = reading ? [...reading.refused, ...reading.faint] : [];

  return (
    <>
      <SettingRow label="Custom scheme" description="Colours written by an AI of your choice">
        <Button
          ref={toggleRef}
          variant="outline"
          size="sm"
          className="h-7 px-2 text-xs scroll-mt-8"
          aria-expanded={isOpen}
          aria-controls={boxId}
          onClick={() => (isOpen ? close() : setIsOpen(true))}
        >
          {isOpen ? "Cancel" : settings.customScheme ? "Replace" : "Add"}
        </Button>
      </SettingRow>

      {isOpen && (
        <div ref={boxRef} id={boxId} className="flex min-w-0 flex-col gap-3 py-3 border-b border-border last:border-0">
          <div className="flex items-start justify-between gap-4">
            <div className="space-y-2 text-xs text-muted-foreground">
              <p>Give the prompt to any AI, then paste its answer below.</p>
              <p>
                <span className="font-medium text-foreground">A coding agent does it best</span>, one that works on your
                computer, like Claude Code or Codex. It puts the colours on Yapit itself, looks at them and tries again,
                and you watch this page change.
                {isAnonymous && (
                  <> For that, <Link to="/auth/sign-in" className="text-primary hover:underline">sign in</Link> first.</>
                )}
              </p>
            </div>
            <CopyButton label="Copy prompt" text={SCHEME_PROMPT} onCopy={accountScheme.expectScheme} />
          </div>

          <Textarea
            aria-label="The AI's answer"
            aria-invalid={scheme === null}
            aria-describedby={reportId}
            placeholder={"mode: dark\nbackground: #1a1a1a\nsurface: …"}
            spellCheck={false}
            autoCapitalize="off"
            autoCorrect="off"
            className="h-32 field-sizing-fixed resize-y font-mono md:text-xs"
            onChange={(e) => read(e.target.value)}
          />

          <div id={reportId} role="status" className="empty:hidden">
            {report.length > 0 && (
              <ul className={cn("space-y-1 text-xs break-words", scheme ? "text-accent-warning" : "text-destructive")}>
                {report.map((line) => <li key={line}>{line}</li>)}
              </ul>
            )}
          </div>

          {(report.length > 0 || scheme) && (
            <div className="flex justify-end gap-2">
              {report.length > 0 && <CopyButton label="Copy for your AI" text={report.join("\n")} />}
              {scheme && (
                <Button size="sm" className="h-7 px-2 text-xs" onClick={() => keep(scheme)}>
                  Keep
                </Button>
              )}
            </div>
          )}
        </div>
      )}
    </>
  );
}

function CopyButton({ label, text, onCopy }: { label: string; text: string; onCopy?: () => void }) {
  const [outcome, setOutcome] = useState<{ text: string; copied: boolean } | null>(null);
  const current = outcome?.text === text ? outcome : null;

  const copy = async () => {
    onCopy?.();
    try {
      await navigator.clipboard.writeText(text);
      setOutcome({ text, copied: true });
    } catch {
      setOutcome({ text, copied: false });
    }
  };

  // Browsers withhold the clipboard from pages served over plain HTTP, as a self-hosted Yapit may be.
  if (current && !current.copied) {
    return (
      <Textarea
        readOnly
        autoFocus
        aria-label={`${label}: select all of it and copy`}
        value={text}
        onFocus={(e) => e.target.select()}
        className="h-20 min-w-40 flex-1 field-sizing-fixed font-mono md:text-xs"
      />
    );
  }

  return (
    <Button variant="outline" size="sm" className="h-7 px-2 text-xs" onClick={copy}>
      {current ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />}
      {current ? "Copied" : label}
    </Button>
  );
}
