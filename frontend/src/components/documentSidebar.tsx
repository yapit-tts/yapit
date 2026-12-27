import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { Link, useNavigate, useParams } from "react-router";
import {
  Sidebar,
  SidebarContent,
  SidebarGroup,
  SidebarGroupContent,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarHeader,
  SidebarFooter,
  useSidebar,
} from "@/components/ui/sidebar";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogFooter,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Progress } from "@/components/ui/progress";
import { Tooltip, TooltipTrigger, TooltipContent } from "@/components/ui/tooltip";
import { Hint, KeyChip } from "@/components/hint";
import { ChevronUp, Loader2, User2, LogOut, LogIn, Trash2, Pencil, CreditCard, Lightbulb, Settings, Info, Link2, Check, Sun, Moon, Search, Sparkles } from "lucide-react";
import { useApi } from "@/api";
import { useAuth } from "@/hooks/useAuthUser";
import { useSubscription } from "@/hooks/useSubscription";
import { useIsMobile } from "@/hooks/use-mobile";
import { useSettings, useIsDark } from "@/hooks/useSettings";
import { useDocuments, type DocumentItem } from "@/hooks/useDocuments";
import { WhatsNewRow } from "@/components/whatsNewRow";
import { subscribeNewsSeen, unseenNews } from "@/lib/newsSeen";
import { cn } from "@/lib/utils";

const formatCompact = (n: number): string => {
  const abs = Math.abs(n);
  const sign = n < 0 ? "-" : "";
  if (abs >= 1_000_000) return sign + `${(abs / 1_000_000).toFixed(1)}M`;
  if (abs >= 1_000) return sign + `${Math.round(abs / 1_000)}K`;
  return n.toString();
};

interface SubscriptionSummary {
  plan: { tier: string; name: string };
  subscription: { status: string } | null;
  limits: { premium_voice_characters: number | null; ocr_tokens: number | null };
  usage: { premium_voice_characters: number; ocr_tokens: number };
  extra_balances?: {
    rollover_tokens: number;
    rollover_voice_chars: number;
    purchased_tokens: number;
    purchased_voice_chars: number;
  };
}

function ThemeToggle() {
  const { setSettings } = useSettings();
  const isDark = useIsDark();

  return (
    <SidebarMenuItem>
      <SidebarMenuButton
        size="lg"
        onClick={() => setSettings({ theme: isDark ? "light" : "dark" })}
      >
        {isDark
          ? <Sun className="h-4 w-4 text-muted-foreground" />
          : <Moon className="h-4 w-4 text-muted-foreground" />}
        <span>{isDark ? "Light mode" : "Dark mode"}</span>
      </SidebarMenuButton>
    </SidebarMenuItem>
  );
}

interface DocumentRowProps {
  doc: DocumentItem;
  isActive: boolean;
  justShared: boolean;
  onOpen: () => void;
  onRename: () => void;
  onShareToggle: () => void;
  onDelete: () => void;
}

export function DocumentRow({ doc, isActive, justShared, onOpen, onRename, onShareToggle, onDelete }: DocumentRowProps) {
  const [deleteArmed, setDeleteArmed] = useState(false);
  const deleteRef = useRef<HTMLButtonElement>(null);

  // A tap on iOS neither focuses the button nor leaves the row, so a press anywhere else is what disarms it there
  useEffect(() => {
    if (!deleteArmed) return;
    const disarmUnlessDelete = (e: PointerEvent) => {
      if (!deleteRef.current?.contains(e.target as Node)) setDeleteArmed(false);
    };
    document.addEventListener("pointerdown", disarmUnlessDelete, true);
    return () => document.removeEventListener("pointerdown", disarmUnlessDelete, true);
  }, [deleteArmed]);
  const title = doc.title || "Untitled";

  return (
    <SidebarMenuItem onMouseLeave={() => setDeleteArmed(false)}>
      <SidebarMenuButton
        asChild
        isActive={isActive}
        size="lg"
        className="group-hover/menu-item:bg-sidebar-accent group-has-focus-visible/menu-item:bg-sidebar-accent [@media(hover:none)]:pr-[6rem]"
      >
        <Link to={`/listen/${doc.id}`} state={{ documentTitle: doc.title }} onClick={onOpen}>
          <span className="truncate" title={title}>{title}</span>
        </Link>
      </SidebarMenuButton>
      <div
        className={cn(
          "absolute inset-y-0 right-1 flex items-center gap-0.5 pl-1 rounded-md",
          "bg-sidebar-accent opacity-0 pointer-events-none",
          "group-hover/menu-item:opacity-100 group-hover/menu-item:pointer-events-auto group-has-focus-visible/menu-item:opacity-100",
          "[@media(hover:none)]:opacity-100 [@media(hover:none)]:pointer-events-auto [@media(hover:none)]:bg-transparent",
          isActive && "opacity-100 pointer-events-auto",
        )}
      >
        <Hint content="Rename">
          <button type="button" aria-label="Rename" onClick={onRename} className={rowActionClass}>
            <Pencil />
          </button>
        </Hint>
        <Hint open={justShared || undefined} content={doc.is_public
          ? (justShared ? "Link copied" : "Shared: anyone with the link can listen. Click to stop sharing.")
          : "Share: anyone with the link can listen. Copies the link."}>
          <button
            type="button"
            aria-label={doc.is_public ? "Stop sharing" : "Share"}
            onClick={onShareToggle}
            className={cn(rowActionClass, doc.is_public && "text-primary hover:text-primary")}
          >
            {justShared ? <Check /> : <Link2 />}
          </button>
        </Hint>
        <Hint open={deleteArmed || undefined} content={deleteArmed ? "Click again to delete" : "Delete"}>
          <button
            ref={deleteRef}
            type="button"
            aria-label={deleteArmed ? "Click again to delete" : "Delete"}
            onClick={() => deleteArmed ? onDelete() : setDeleteArmed(true)}
            onBlur={() => setDeleteArmed(false)}
            className={cn(rowActionClass, deleteArmed && "bg-destructive text-white hover:bg-destructive hover:text-white")}
          >
            <Trash2 />
          </button>
        </Hint>
      </div>
    </SidebarMenuItem>
  );
}

const rowActionClass = "flex size-7 items-center justify-center rounded-md text-sidebar-foreground/70 outline-hidden hover:bg-sidebar hover:text-sidebar-foreground focus-visible:ring-2 ring-sidebar-ring [&>svg]:size-4";

function DocumentSidebar() {
  const { documents, setDocuments, isLoading, hasMore, isFetchingMore, loadMore } = useDocuments();
  const sentinelRef = useRef<HTMLLIElement | null>(null);
  const [renameDoc, setRenameDoc] = useState<DocumentItem | null>(null);
  const [newTitle, setNewTitle] = useState("");
  const [subscription, setSubscription] = useState<SubscriptionSummary | null>(null);
  const [justSharedId, setJustSharedId] = useState<string | null>(null);
  const { api, isAnonymous } = useApi();
  const navigate = useNavigate();
  const { documentId } = useParams();
  const { user, authEnabled, signOut } = useAuth();
  const { billingEnabled } = useSubscription();
  const isMobile = useIsMobile();
  const { setOpenMobile } = useSidebar();
  const menuButtonRef = useRef<HTMLButtonElement>(null);
  const hasNews = useSyncExternalStore(subscribeNewsSeen, unseenNews) !== null;
  const closeMobileSheet = () => { if (isMobile) setOpenMobile(false); };

  useEffect(() => {
    if (isAnonymous) return;

    api.get<SubscriptionSummary>("/v1/users/me/subscription")
      .then((r) => setSubscription(r.data))
      .catch(() => {});
  }, [api, isAnonymous, user]);

  useEffect(() => {
    const el = sentinelRef.current;
    if (!el || !hasMore) return;

    const root = el.closest('[data-sidebar="content"]') as HTMLElement | null;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) loadMore();
      },
      { root, rootMargin: "200px" },
    );
    observer.observe(el);
    return () => observer.disconnect();
  }, [hasMore, loadMore]);

  const handleDeleteDocument = async (docId: string) => {
    try {
      await api.delete(`/v1/documents/${docId}`);
      setDocuments(prev => prev.filter(d => d.id !== docId));
      if (documentId === docId) {
        navigate("/");
      }
    } catch (error) {
      console.error("Failed to delete document:", error);
    }
  };

  const openRenameDialog = (doc: DocumentItem) => {
    setRenameDoc(doc);
    setNewTitle(doc.title || "");
  };

  const handleRenameDocument = async () => {
    if (!renameDoc) return;
    try {
      await api.patch(`/v1/documents/${renameDoc.id}`, { title: newTitle || null });
      setDocuments(prev =>
        prev.map(d => (d.id === renameDoc.id ? { ...d, title: newTitle || null } : d))
      );
      setRenameDoc(null);
    } catch (error) {
      console.error("Failed to rename document:", error);
      alert("Failed to rename document");
    }
  };

  const handleShareToggle = async (doc: DocumentItem) => {
    const newIsPublic = !doc.is_public;
    try {
      await api.patch(`/v1/documents/${doc.id}`, { is_public: newIsPublic });
      setDocuments(prev =>
        prev.map(d => (d.id === doc.id ? { ...d, is_public: newIsPublic } : d))
      );
      if (newIsPublic) {
        const url = `${window.location.origin}/listen/${doc.id}`;
        await navigator.clipboard.writeText(url);
        setJustSharedId(doc.id);
        setTimeout(() => setJustSharedId(null), 2000);
      }
    } catch (error) {
      console.error("Failed to update sharing:", error);
    }
  };

  const handleAuth = () => {
    if (!authEnabled) return;
    closeMobileSheet();
    if (user) {
      signOut()
        .then(() => navigate("/"))
        .catch((err) => console.error("Sign-out failed:", err));
    } else {
      navigate("/auth/sign-in");
    }
  };

  return (
    <Sidebar>
      <SidebarHeader className="border-b border-sidebar-border">
        <SidebarMenu>
          <SidebarMenuItem>
            <SidebarMenuButton
              size="lg"
              onClick={() => {
                closeMobileSheet();
                if (location.pathname === "/") {
                  window.dispatchEvent(new CustomEvent("reset-input"));
                } else {
                  navigate("/");
                }
              }}
            >
              <img src="/favicon.svg" alt="Yapit" className="size-10" />
              <div className="flex flex-col gap-0.5 leading-none">
                <span className="font-semibold text-lg">yapit</span>
                <span className="text-sm text-muted-foreground">text to speech</span>
              </div>
            </SidebarMenuButton>
          </SidebarMenuItem>
        </SidebarMenu>
      </SidebarHeader>

      <SidebarContent>
        <SidebarGroup>
          <button
            type="button"
            aria-label="Search documents"
            onClick={() => {
              closeMobileSheet();
              window.dispatchEvent(new CustomEvent("open-command-palette"));
            }}
            className="relative text-sidebar-foreground/70 hover:bg-sidebar-accent hover:text-sidebar-accent-foreground ring-sidebar-ring flex h-8 w-full shrink-0 items-center gap-2 rounded-md px-2 text-xs outline-hidden focus-visible:ring-2"
          >
            <Search className="size-4" />
            <KeyChip shortcut="search" className="right-1 top-1/2 -translate-y-1/2" />
          </button>
          <SidebarGroupContent>
            <SidebarMenu>
              {isLoading ? (
                <div className="flex items-center justify-center py-4">
                  <Loader2 className="h-4 w-4 animate-spin text-muted-foreground" />
                </div>
              ) : documents.length === 0 ? (
                <div className="px-3 py-4 text-sm text-muted-foreground">
                  No documents yet
                </div>
              ) : (
                <>
                {documents.map((doc) => (
                  <DocumentRow
                    key={doc.id}
                    doc={doc}
                    isActive={documentId === doc.id}
                    justShared={justSharedId === doc.id}
                    onOpen={closeMobileSheet}
                    onRename={() => openRenameDialog(doc)}
                    onShareToggle={() => handleShareToggle(doc)}
                    onDelete={() => handleDeleteDocument(doc.id)}
                  />
                ))}
                {hasMore && <li ref={sentinelRef} className="h-px" aria-hidden />}
                {isFetchingMore && (
                  <div className="flex items-center justify-center py-2">
                    <Loader2 className="h-4 w-4 animate-spin text-muted-foreground" />
                  </div>
                )}
                </>
              )}
            </SidebarMenu>
          </SidebarGroupContent>
        </SidebarGroup>
      </SidebarContent>

      <SidebarFooter className="border-t border-sidebar-border">
        <SidebarMenu>
          <WhatsNewRow menuButton={menuButtonRef} onOpened={closeMobileSheet} />

          {/* Subscription / Plan button (hidden when billing is disabled) */}
          {billingEnabled && <SidebarMenuItem>
            <Tooltip>
              <TooltipTrigger asChild>
                <SidebarMenuButton asChild size="lg" className="h-auto py-3">
                  <Link to="/pricing" onClick={closeMobileSheet}>
                    <div className="flex flex-col w-full gap-1">
                      <div className="flex items-center gap-2">
                        <CreditCard className="h-4 w-4 text-primary shrink-0" />
                        <span className="truncate font-medium">
                          {subscription?.plan.name ?? "Free"} Plan
                        </span>
                      </div>
                      {subscription?.subscription && subscription.limits.premium_voice_characters !== null && subscription.limits.premium_voice_characters > 0 && (() => {
                        const usagePct = (subscription.usage.premium_voice_characters / subscription.limits.premium_voice_characters) * 100;
                        const isNearLimit = usagePct >= 95;
                        return (
                          <div className="w-full pl-6">
                            <Progress
                              value={Math.min(100, usagePct)}
                              className="h-1.5"
                              indicatorClassName={isNearLimit ? "bg-[oklch(0.7_0.12_70)]" : undefined}
                            />
                          </div>
                        );
                      })()}
                    </div>
                  </Link>
                </SidebarMenuButton>
              </TooltipTrigger>
              <TooltipContent side="right" hidden={isMobile}>
                {subscription?.subscription ? (
                  <div className="space-y-1">
                    {subscription.limits.premium_voice_characters !== null && subscription.limits.premium_voice_characters > 0 && (
                      <p>
                        Voice: {formatCompact(subscription.usage.premium_voice_characters)} / {formatCompact(subscription.limits.premium_voice_characters)}
                        {(() => {
                          const extra = (subscription.extra_balances?.rollover_voice_chars ?? 0) + (subscription.extra_balances?.purchased_voice_chars ?? 0);
                          if (extra === 0) return null;
                          return <span> ({extra > 0 ? "+" : ""}{formatCompact(extra)})</span>;
                        })()}
                      </p>
                    )}
                    {subscription.limits.ocr_tokens !== null && subscription.limits.ocr_tokens > 0 && (
                      <p>
                        AI Transform: {formatCompact(subscription.usage.ocr_tokens)} / {formatCompact(subscription.limits.ocr_tokens)}
                        {(() => {
                          const extra = (subscription.extra_balances?.rollover_tokens ?? 0) + (subscription.extra_balances?.purchased_tokens ?? 0);
                          if (extra === 0) return null;
                          return <span> ({extra > 0 ? "+" : ""}{formatCompact(extra)})</span>;
                        })()}
                      </p>
                    )}
                  </div>
                ) : (
                  <p>Click to view plans</p>
                )}
              </TooltipContent>
            </Tooltip>
          </SidebarMenuItem>}

          {/* Tips button */}
          <SidebarMenuItem>
            <SidebarMenuButton asChild size="lg">
              <Link to="/tips" onClick={closeMobileSheet}>
                <Lightbulb className="h-4 w-4 text-muted-foreground" />
                <span>Tips</span>
              </Link>
            </SidebarMenuButton>
          </SidebarMenuItem>

          {/* Theme toggle */}
          <ThemeToggle />

          {/* User button */}
          <SidebarMenuItem>
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <SidebarMenuButton ref={menuButtonRef} size="lg">
                  <User2 />
                  <span className="truncate">
                    {user?.name || user?.email || (authEnabled ? "Guest" : "Settings")}
                  </span>
                  <ChevronUp className="ml-auto" />
                </SidebarMenuButton>
              </DropdownMenuTrigger>
              <DropdownMenuContent
                side="top"
                className="min-w-[var(--radix-popper-anchor-width)]"
              >
                {(user || !authEnabled) && (
                  <DropdownMenuItem onClick={() => { closeMobileSheet(); navigate("/account"); }}>
                    <Settings className="mr-2 h-4 w-4" />
                    Account
                  </DropdownMenuItem>
                )}
                <DropdownMenuItem onClick={() => { closeMobileSheet(); navigate("/about"); }}>
                  <Info className="mr-2 h-4 w-4" />
                  About
                </DropdownMenuItem>
                {!hasNews && (
                  <DropdownMenuItem onClick={() => { closeMobileSheet(); navigate("/whats-new"); }}>
                    <Sparkles className="mr-2 h-4 w-4" />
                    What's new
                  </DropdownMenuItem>
                )}
                {authEnabled && (
                  <>
                    <DropdownMenuSeparator />
                    <DropdownMenuItem
                      onClick={handleAuth}
                      className={user ? "hover:bg-muted-warm focus:bg-muted-warm" : ""}
                    >
                      {user ? (
                        <>
                          <LogOut className="mr-2 h-4 w-4" />
                          Sign out
                        </>
                      ) : (
                        <>
                          <LogIn className="mr-2 h-4 w-4" />
                          Sign in or sign up
                        </>
                      )}
                    </DropdownMenuItem>
                  </>
                )}
              </DropdownMenuContent>
            </DropdownMenu>
          </SidebarMenuItem>
        </SidebarMenu>
      </SidebarFooter>

      <Dialog open={renameDoc !== null} onOpenChange={(open) => !open && setRenameDoc(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Rename Document</DialogTitle>
          </DialogHeader>
          <Input
            value={newTitle}
            onChange={(e) => setNewTitle(e.target.value)}
            placeholder="Document title"
            maxLength={500}
            onKeyDown={(e) => e.key === "Enter" && handleRenameDocument()}
          />
          <DialogFooter>
            <Button variant="outline" onClick={() => setRenameDoc(null)}>
              Cancel
            </Button>
            <Button onClick={handleRenameDocument}>Save</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </Sidebar>
  );
}

export { DocumentSidebar };
