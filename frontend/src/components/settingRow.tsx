import { Label } from "@/components/ui/label";
import { cn } from "@/lib/utils";

export function SectionHeading({ children, first }: { children: React.ReactNode; first?: boolean }) {
  return (
    <div className={cn(!first && "mt-6", "mb-2 text-xs font-medium text-muted-foreground uppercase tracking-wide")}>
      {children}
    </div>
  );
}

export function SettingRow({
  label,
  description,
  children,
}: {
  label: string;
  description?: string;
  children: React.ReactNode;
}) {
  return (
    <div className="flex items-center justify-between py-3 border-b border-border last:border-0">
      <div className={cn("flex flex-col gap-0.5", description && "pr-3")}>
        <Label className="text-sm font-medium">{label}</Label>
        {description && (
          <span className="text-xs text-muted-foreground">{description}</span>
        )}
      </div>
      {children}
    </div>
  );
}
