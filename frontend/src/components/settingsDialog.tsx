import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Switch } from "@/components/ui/switch";
import { Button } from "@/components/ui/button";
import { AppearanceSettings } from "@/components/appearanceSettings";
import { SettingRow } from "@/components/settingRow";
import { Settings } from "lucide-react";
import { useLocation, useNavigate, useSearchParams } from "react-router";
import { useSettings, type ContentWidth, type ScrollPosition } from "@/hooks/useSettings";
import { cn } from "@/lib/utils";
import { useIsMobile } from "@/hooks/use-mobile";

interface SettingsDialogProps {
  size?: "default" | "lg";
}

export function SettingsDialog({ size = "default" }: SettingsDialogProps) {
  const buttonClass = size === "lg" ? "h-10 w-10" : "";
  const iconClass = size === "lg" ? "h-5 w-5" : "h-4 w-4";

  return (
    <Dialog>
      <DialogTrigger asChild>
        <Button variant="ghost" size="icon" className={buttonClass}>
          <Settings className={iconClass} />
        </Button>
      </DialogTrigger>
      <SettingsContent />
    </Dialog>
  );
}

/** The settings at Custom scheme, on any page whose address says `?settings=custom-scheme`; closing them takes that off. */
export function AddressedSettings() {
  const [params] = useSearchParams();
  const { hash, state } = useLocation();
  const navigate = useNavigate();

  const close = () => {
    const rest = new URLSearchParams(params);
    rest.delete("settings");
    navigate({ search: rest.toString(), hash }, { replace: true, state });
  };

  return (
    <Dialog open={params.get("settings") === "custom-scheme"} onOpenChange={(open) => !open && close()}>
      <SettingsContent atCustomScheme />
    </Dialog>
  );
}

function SettingsContent({ atCustomScheme = false }: { atCustomScheme?: boolean }) {
  const { settings, setSettings } = useSettings();
  const isMobile = useIsMobile();

  return (
    <DialogContent className="sm:max-w-md max-h-[calc(100dvh-2rem)] overflow-y-auto">
      <DialogHeader>
        <DialogTitle>Settings</DialogTitle>
      </DialogHeader>

      <div className="flex flex-col">
        <AppearanceSettings label="Appearance" atCustomScheme={atCustomScheme} />

        <SettingRow
          label="Scroll on restore"
          description="Scroll to saved position when opening a document"
        >
          <Switch
            checked={settings.scrollOnRestore}
            onCheckedChange={(checked) =>
              setSettings({ scrollOnRestore: checked })
            }
          />
        </SettingRow>

        <SettingRow
          label="Live scroll tracking"
          description="Keep current block centered during playback"
        >
          <Switch
            checked={settings.liveScrollTracking}
            onCheckedChange={(checked) =>
              setSettings({ liveScrollTracking: checked })
            }
          />
        </SettingRow>

        <SettingRow
          label="Bionic reading"
          description="Bold the start of each word to guide your eyes"
        >
          <Switch
            checked={settings.bionicReading}
            onCheckedChange={(checked) =>
              setSettings({ bionicReading: checked })
            }
          />
        </SettingRow>

        {!isMobile && (
          <SettingRow
            label="Content width"
            description="Maximum width of document text"
          >
            <div className="flex gap-1">
              {(["narrow", "medium", "wide", "full"] as ContentWidth[]).map((width) => (
                <button
                  key={width}
                  onClick={() => setSettings({ contentWidth: width })}
                  className={cn(
                    "px-2 py-1 text-xs rounded transition-colors capitalize",
                    settings.contentWidth === width
                      ? "bg-primary text-primary-foreground"
                      : "bg-muted hover:bg-muted/80 text-muted-foreground"
                  )}
                >
                  {width}
                </button>
              ))}
            </div>
          </SettingRow>
        )}

        <SettingRow
          label="Scroll position"
          description="Where the current block appears on screen"
        >
          <div className="flex gap-1">
            {(["top", "center", "bottom"] as ScrollPosition[]).map((pos) => (
              <button
                key={pos}
                onClick={() => setSettings({ scrollPosition: pos })}
                className={cn(
                  "px-2 py-1 text-xs rounded transition-colors capitalize",
                  settings.scrollPosition === pos
                    ? "bg-primary text-primary-foreground"
                    : "bg-muted hover:bg-muted/80 text-muted-foreground"
                )}
              >
                {pos}
              </button>
            ))}
          </div>
        </SettingRow>

      </div>
    </DialogContent>
  );
}
