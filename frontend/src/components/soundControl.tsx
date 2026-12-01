import { Button } from "@/components/ui/button";
import { Slider } from "@/components/ui/slider";
import { Play, Pause, Volume2, Volume1, VolumeX, SkipBack, SkipForward, Loader2, Square, WifiOff, ChevronUp, X, PanelLeft, List, AlertTriangle, Info } from "lucide-react";
import { useEffect, useState, useRef, useCallback, useMemo, memo } from "react";
import { useNavigate, Link } from "react-router";
import { VoicePicker } from "@/components/voicePicker";
import { KeyChip } from "@/components/hint";
import { SettingsDialog } from "@/components/settingsDialog";
import { type VoiceSelection, setVoiceSelection, isKokoroModel, KOKORO_SLUG, KOKORO_BROWSER_SLUG } from "@/lib/voiceSelection";
import { useSidebar } from "@/components/ui/sidebar";
import { useOutlinerOptional } from "@/hooks/useOutliner";
import { OUTLINER_WIDTH } from "@/components/outlinerSidebar";
import { useCanUseLocalTTS } from "@/hooks/useCanUseLocalTTS";
import { useProgressBarInteraction } from "@/hooks/useProgressBarInteraction";
import { AudioJobBanner } from "@/components/audioJobBanner";
import type { AudioJob } from "@/lib/audioJob";
import { useDismissableBanner } from "@/hooks/useDismissableBanner";

type BlockState = 'pending' | 'synthesizing' | 'cached';

// iOS/iPadOS: volume is hardware-only, slider is a no-op.
// Probe is unreliable (some iOS versions report volume as writable), so also UA-check.
const _isIOS = /iPad|iPhone|iPod/.test(navigator.userAgent) ||
  (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
const _probe = document.createElement("audio");
_probe.volume = 0.5;
const VOLUME_SETTABLE = !_isIOS && _probe.volume === 0.5;

// Hook for repeat-on-hold with acceleration (like volume buttons)
function useRepeatOnHold(callback: () => void, disabled?: boolean) {
  const intervalRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const timeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const currentDelayRef = useRef(400);
  const isActiveRef = useRef(false);
  const lastTouchTimeRef = useRef(0);
  const callbackRef = useRef(callback);

  // Keep callback ref up to date
  useEffect(() => {
    callbackRef.current = callback;
  }, [callback]);

  const INITIAL_DELAY = 400; // Wait before starting to repeat
  const START_INTERVAL = 350; // First repeat interval
  const MIN_INTERVAL = 75; // Fastest repeat interval
  const ACCELERATION = 0.92; // Multiply interval by this each repeat (gentler ramp)

  const stop = useCallback(() => {
    isActiveRef.current = false;
    if (intervalRef.current) {
      clearInterval(intervalRef.current);
      intervalRef.current = null;
    }
    if (timeoutRef.current) {
      clearTimeout(timeoutRef.current);
      timeoutRef.current = null;
    }
    currentDelayRef.current = START_INTERVAL;
  }, []);

  const startRepeating = useCallback(() => {
    if (disabled || !isActiveRef.current) return;

    const repeat = () => {
      if (!isActiveRef.current) return;
      callbackRef.current(); // Use ref to always get latest callback
      currentDelayRef.current = Math.max(MIN_INTERVAL, currentDelayRef.current * ACCELERATION);
      intervalRef.current = setTimeout(repeat, currentDelayRef.current) as unknown as ReturnType<typeof setInterval>;
    };

    timeoutRef.current = setTimeout(repeat, INITIAL_DELAY);
  }, [disabled]); // Remove callback from deps since we use ref

  const handleMouseDown = useCallback((e: React.MouseEvent) => {
    if (disabled || Date.now() - lastTouchTimeRef.current < 500) return;
    e.preventDefault();
    isActiveRef.current = true;
    callbackRef.current();
    startRepeating();
  }, [disabled, startRepeating]);

  const handleTouchStart = useCallback(() => {
    if (disabled) return;
    lastTouchTimeRef.current = Date.now();
    isActiveRef.current = true;
    callbackRef.current();
    startRepeating();
  }, [disabled, startRepeating]);

  // Cleanup on unmount
  useEffect(() => stop, [stop]);

  return {
    onMouseDown: handleMouseDown,
    onMouseUp: stop,
    onMouseLeave: stop,
    onTouchStart: handleTouchStart,
    onTouchEnd: stop,
    onTouchCancel: stop,
  };
}

// Switch to smooth gradient visualization for documents with many blocks
const SMOOTH_THRESHOLD = 100;

interface ProgressBarProps {
  blockStates: BlockState[];
  currentBlock: number;
  onBlockClick: (idx: number) => void;
  onBlockHover?: (idx: number | null, isDragging: boolean) => void;
  visualToAbsolute?: (visualIdx: number) => number; // For filtered playback
}

function SmoothProgressBar({ blockStates, currentBlock, onBlockClick, onBlockHover, visualToAbsolute }: ProgressBarProps) {
  const numBlocks = blockStates.length;
  const { barRef, seekPosition, handlers } = useProgressBarInteraction({
    numBlocks, onBlockClick, onBlockHover, visualToAbsolute,
  });

  const gradient = useMemo(() => {
    if (numBlocks === 0) return 'transparent';

    const stateToColor = (state: BlockState, isCurrent: boolean) => {
      if (isCurrent) return 'var(--primary)';
      if (state === 'cached') return 'var(--muted)';
      if (state === 'synthesizing') return 'var(--synthesizing)';
      return 'color-mix(in oklch, var(--muted-warm) 50%, transparent)';
    };

    const stops: string[] = [];
    let currentState = blockStates[0];
    let currentIsCurrent = currentBlock === 0;
    let startPct = 0;

    for (let i = 1; i <= numBlocks; i++) {
      const isCurrent = i === currentBlock;
      const state = i < numBlocks ? blockStates[i] : currentState;
      const nextIsCurrent = i < numBlocks ? i === currentBlock : false;

      if (i === numBlocks || state !== currentState || isCurrent !== currentIsCurrent) {
        const endPct = (i / numBlocks) * 100;
        const color = stateToColor(currentState, currentIsCurrent);
        stops.push(`${color} ${startPct}%`);
        stops.push(`${color} ${endPct}%`);
        startPct = endPct;
        currentState = state;
        currentIsCurrent = nextIsCurrent;
      }
    }

    return `linear-gradient(to right, ${stops.join(', ')})`;
  }, [blockStates, currentBlock, numBlocks]);

  const currentPct = numBlocks > 0 ? (currentBlock / numBlocks) * 100 : 0;

  return (
    <div
      ref={barRef}
      className="flex-1 h-10 md:h-5 rounded overflow-hidden cursor-pointer relative touch-none"
      style={{ background: gradient }}
      {...handlers}
      role="slider"
      aria-valuemin={1}
      aria-valuemax={numBlocks}
      aria-valuenow={currentBlock + 1}
      tabIndex={0}
    >
      <div
        className="absolute top-0 bottom-0 w-1 pointer-events-none"
        style={{
          left: `${currentPct}%`,
          transform: 'translateX(-50%)',
          backgroundColor: 'var(--primary)',
          boxShadow: '0 0 6px var(--audio-glow)',
        }}
      />
      {seekPosition !== null && seekPosition !== currentBlock && (
        <div
          className="absolute top-0 bottom-0 w-1 pointer-events-none"
          style={{
            left: `${(seekPosition / numBlocks) * 100}%`,
            transform: 'translateX(-50%)',
            backgroundColor: 'var(--primary)',
            boxShadow: '0 0 6px var(--audio-glow)',
          }}
        />
      )}
    </div>
  );
}

function BlockyProgressBar({ blockStates, currentBlock, onBlockClick, onBlockHover, visualToAbsolute }: ProgressBarProps) {
  const numBlocks = blockStates.length;
  const { barRef, seekPosition, handlers } = useProgressBarInteraction({
    numBlocks, onBlockClick, onBlockHover, visualToAbsolute,
  });

  if (numBlocks === 0) {
    return <div className="flex-1 h-10 md:h-5 bg-muted rounded" />;
  }

  return (
    <div
      ref={barRef}
      className="flex-1 flex items-center h-10 md:h-5 bg-muted/30 rounded overflow-hidden touch-none cursor-pointer"
      {...handlers}
    >
      {blockStates.map((state, idx) => {
        const isCurrent = idx === currentBlock;
        const isSeekTarget = seekPosition === idx && seekPosition !== currentBlock;

        let bgColor = 'bg-muted-warm/50';
        if (state === 'synthesizing') bgColor = 'bg-yellow-500/40';
        else if (state === 'cached') bgColor = 'bg-muted';

        if (isCurrent || isSeekTarget) {
          bgColor = 'bg-primary';
        }

        return (
          <div
            key={idx}
            className={`h-full ${bgColor}`}
            style={{
              flex: '1 1 0',
              minWidth: 0,
              borderRight: idx < numBlocks - 1 ? '1px solid color-mix(in oklch, var(--foreground), transparent 90%)' : 'none',
            }}
          />
        );
      })}
    </div>
  );
}

interface ProgressBarValues {
  estimated_ms: number | undefined;
  numberOfBlocks: number | undefined;
  currentBlock: number | undefined;
  setCurrentBlock: (value: number) => void;
  onBlockHover?: (idx: number | null, isDragging: boolean) => void;
  audioProgress: number;
  blockStates: BlockState[];
  visualToAbsolute?: (visualIdx: number) => number; // For filtered playback
}

interface Props {
  isPlaying: boolean;
  isBuffering: boolean;
  isSynthesizing: boolean;
  isReconnecting?: boolean;
  connectionError?: string | null;
  onPlay: () => void;
  onPause: () => void;
  onCancelSynthesis: () => void;
  onSkipBack: () => void;
  onSkipForward: () => void;
  progressBarValues: ProgressBarValues;
  volume: number;
  onVolumeChange: (value: number) => void;
  playbackSpeed: number;
  onSpeedChange: (value: number) => void;
  voiceSelection: VoiceSelection;
  onVoiceChange: (selection: VoiceSelection) => void;
  playbackError?: string | null;
  serverTTSError?: string | null;
  serverTTSRecoverable?: boolean;
  browserTTSError?: string | null;
  browserTTSDevice?: "webgpu" | "wasm" | null;
  audioJob: AudioJob | null;
  onOpenAudioPanel: () => void;
}

function msToTime(duration: number | undefined): string {
  if (duration == undefined || duration <= 0) return "0:00";

  const totalSeconds = Math.floor(duration / 1000);
  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const seconds = totalSeconds % 60;

  if (hours > 0) {
    return `${hours}:${minutes.toString().padStart(2, "0")}:${seconds.toString().padStart(2, "0")}`;
  }
  return `${minutes}:${seconds.toString().padStart(2, "0")}`;
}

const SoundControl = memo(function SoundControl({
  isPlaying,
  isBuffering,
  isSynthesizing,
  isReconnecting,
  connectionError,
  onPlay,
  onPause,
  onCancelSynthesis,
  onSkipBack,
  onSkipForward,
  progressBarValues,
  volume,
  onVolumeChange,
  playbackSpeed,
  onSpeedChange,
  voiceSelection,
  onVoiceChange,
  playbackError,
  serverTTSError,
  serverTTSRecoverable,
  browserTTSError,
  browserTTSDevice,
  audioJob,
  onOpenAudioPanel,
}: Props) {
  const { estimated_ms, numberOfBlocks, currentBlock, setCurrentBlock, onBlockHover, audioProgress, blockStates, visualToAbsolute } = progressBarValues;
  const [progressDisplay, setProgressDisplay] = useState("0:00");
  const [durationDisplay, setDurationDisplay] = useState("0:00");
  const [isHoveringSpinner, setIsHoveringSpinner] = useState(false);
  const [isMobileExpanded, setIsMobileExpanded] = useState(false);
  const [isHoveringProgressBar, setIsHoveringProgressBar] = useState(false);
  const [hoveredBlock, setHoveredBlock] = useState<number | null>(null);
  const [isDraggingProgressBar, setIsDraggingProgressBar] = useState(false);
  const navigate = useNavigate();

  const usageLimitError = (serverTTSError && serverTTSRecoverable === false) ? serverTTSError : null;
  const isUsingPremium = !isKokoroModel(voiceSelection.model);
  const isUsingKokoroServer = voiceSelection.model === KOKORO_SLUG;
  const isUsingBrowser = voiceSelection.model === KOKORO_BROWSER_SLUG;

  // Plain useState, not useDismissableBanner: banner buttons change the voice model,
  // which would reset the dismissed state and re-show the banner. handlePlay resets instead.
  const [quotaDismissed, setQuotaDismissed] = useState(false);

  const showQuotaBanner = usageLimitError && !quotaDismissed && !isUsingBrowser;

  // Wrap onPlay to reset dismissed state (so modal shows again on retry)
  const handlePlay = useCallback(() => {
    setQuotaDismissed(false);
    setSynthErrorDismissed(false);
    onPlay();
  }, [onPlay]);

  const handleSwitchToKokoro = useCallback(() => {
    const newSelection: VoiceSelection = {
      ...voiceSelection,
      model: KOKORO_SLUG,
      voiceSlug: "af_heart",
    };
    onVoiceChange(newSelection);
    setVoiceSelection(newSelection);
    setQuotaDismissed(true);
  }, [voiceSelection, onVoiceChange]);

  const handleUpgradePlan = useCallback(() => {
    setQuotaDismissed(true);
    navigate("/pricing");
  }, [navigate]);

  const canUseLocalTTS = useCanUseLocalTTS();

  const handleSwitchToLocal = useCallback(() => {
    const newSelection: VoiceSelection = {
      ...voiceSelection,
      model: KOKORO_BROWSER_SLUG,
      voiceSlug: voiceSelection.voiceSlug.startsWith("af_") || voiceSelection.voiceSlug.startsWith("am_")
        ? voiceSelection.voiceSlug
        : "af_heart",
    };
    onVoiceChange(newSelection);
    setVoiceSelection(newSelection);
    setQuotaDismissed(true);
  }, [voiceSelection, onVoiceChange]);

  const [browserErrorDismissed, setBrowserErrorDismissed] = useDismissableBanner(voiceSelection.model);
  const showBrowserErrorBanner = isUsingBrowser && browserTTSError && !browserErrorDismissed;

  // WASM fallback info banner — localStorage, persists across sessions
  const WASM_DISMISSED_KEY = "yapit_wasm_info_dismissed";
  const [wasmDismissed, setWasmDismissed] = useState(true); // start hidden to prevent flash
  useEffect(() => {
    setWasmDismissed(localStorage.getItem(WASM_DISMISSED_KEY) === "true");
  }, []);
  const handleDismissWasm = useCallback(() => {
    localStorage.setItem(WASM_DISMISSED_KEY, "true");
    setWasmDismissed(true);
  }, []);
  const showWasmBanner = isUsingBrowser && browserTTSDevice === "wasm" && !showBrowserErrorBanner && !wasmDismissed;

  // Synthesis error banner (non-quota server errors like API outage, timeouts)
  const [synthErrorDismissed, setSynthErrorDismissed] = useState(false);
  const showSynthErrorBanner = !!serverTTSError && !usageLimitError && !synthErrorDismissed && !isUsingBrowser;

  // Playback stopped because the browser can't decode the audio at all — no retry will help.
  const showPlaybackErrorBanner = !!playbackError;

  const handleSwitchToCloud = useCallback(() => {
    const newSelection: VoiceSelection = {
      ...voiceSelection,
      model: KOKORO_SLUG,
      voiceSlug: "af_heart",
    };
    onVoiceChange(newSelection);
    setVoiceSelection(newSelection);
    setBrowserErrorDismissed(true);
  }, [voiceSelection, onVoiceChange]);

  // Wrap onBlockHover to track visual hover position for display,
  // and convert to absolute index for document highlighting
  const handleBlockHover = useCallback((visualIdx: number | null, isDragging: boolean) => {
    setHoveredBlock(visualIdx);
    setIsHoveringProgressBar(visualIdx !== null);
    setIsDraggingProgressBar(isDragging);
    const absoluteIdx = visualIdx !== null && visualToAbsolute ? visualToAbsolute(visualIdx) : visualIdx;
    onBlockHover?.(absoluteIdx, isDragging);
  }, [onBlockHover, visualToAbsolute]);

  // Get sidebar state for responsive positioning and mobile toggle
  const { state: sidebarState, isMobile, toggleSidebar } = useSidebar();

  // Get outliner state for mobile toggle (optional - only available when document has sections)
  const outliner = useOutlinerOptional();

  // Measure playbar dimensions for compact layout switching and height reporting
  const playbarRef = useRef<HTMLDivElement>(null);
  const [isCompact, setIsCompact] = useState(isMobile);
  const COMPACT_BREAKPOINT = 640;

  useEffect(() => {
    const el = playbarRef.current;
    if (!el) return;
    const ro = new ResizeObserver(([entry]) => {
      const width = entry.contentRect.width;
      setIsCompact(width < COMPACT_BREAKPOINT);
      document.documentElement.style.setProperty("--playbar-height", `${el.offsetHeight}px`);
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const numBlocks = numberOfBlocks ?? 0;

  // Long-press repeat with acceleration for skip buttons
  const skipBackProps = useRepeatOnHold(onSkipBack, (currentBlock ?? 0) <= 0 && !isPlaying);
  const skipForwardProps = useRepeatOnHold(onSkipForward, (currentBlock ?? 0) >= numBlocks - 1);

  // Hover handlers for play button spinner (show stop icon on hover during buffering)
  const handleSpinnerMouseEnter = useCallback(() => {
    if (isBuffering || isSynthesizing) setIsHoveringSpinner(true);
  }, [isBuffering, isSynthesizing]);
  const handleSpinnerMouseLeave = useCallback(() => setIsHoveringSpinner(false), []);

  const interpolatedProgressRef = useRef(0);
  const lastTickTimeRef = useRef(performance.now());

  // Sync to real engine progress on block transitions
  useEffect(() => {
    interpolatedProgressRef.current = audioProgress;
    lastTickTimeRef.current = performance.now();
    setProgressDisplay(msToTime(audioProgress));
  }, [audioProgress]);

  // While audio is actively playing, tick the display forward every second
  useEffect(() => {
    if (!isPlaying || isSynthesizing) return;
    interpolatedProgressRef.current = audioProgress;
    lastTickTimeRef.current = performance.now();
    const interval = setInterval(() => {
      const now = performance.now();
      const elapsed = now - lastTickTimeRef.current;
      lastTickTimeRef.current = now;
      interpolatedProgressRef.current += elapsed * playbackSpeed;
      setProgressDisplay(msToTime(interpolatedProgressRef.current));
    }, 1000);
    return () => clearInterval(interval);
  }, [isPlaying, isSynthesizing, playbackSpeed]);

  useEffect(() => {
    setDurationDisplay(msToTime(estimated_ms));
  }, [estimated_ms]);

  const blockNum = (currentBlock ?? 0) + 1;

  // Playbar positioning: offset left/right edges to avoid overlapping sidebars
  const playbarLeftClass = isMobile || sidebarState === "collapsed"
    ? "left-0"
    : "left-[var(--sidebar-width)]";
  const playbarRight = isMobile || outliner?.state !== "expanded"
    ? "0" : OUTLINER_WIDTH;

  return (
    <div ref={playbarRef} style={{ right: playbarRight }} className={`fixed bottom-0 bg-background/80 backdrop-blur-lg border-t border-border p-4 transition-[left,right] duration-200 ease-linear ${playbarLeftClass}`}>
      {/* Usage limit banner */}
      {showQuotaBanner && (
        <div className="flex items-center justify-center gap-2 mb-3 py-2 px-4 bg-muted-warm rounded-lg text-sm border border-border">
          <span className="text-foreground font-medium">
            Voice quota reached
          </span>
          <span className="text-muted-foreground mx-1">·</span>
          {isUsingPremium && (
            <Button variant="outline" size="sm" className="h-9 px-3" onClick={handleSwitchToKokoro}>
              Use Kokoro
            </Button>
          )}
          {canUseLocalTTS && isUsingKokoroServer && (
            <Button variant="outline" size="sm" className="h-9 px-3" onClick={handleSwitchToLocal}>
              Use free local
            </Button>
          )}
          <Button variant="default" size="sm" className="h-9 px-3" onClick={handleUpgradePlan}>
            Upgrade
          </Button>
          <button
            onClick={() => setQuotaDismissed(true)}
            className="ml-2 p-2 min-w-11 min-h-11 flex items-center justify-center text-muted-foreground hover:text-foreground hover:bg-accent rounded-md transition-colors"
            aria-label="Dismiss"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      )}

      {/* Browser TTS error banner */}
      {showBrowserErrorBanner && (
        <div className="flex flex-wrap items-center justify-center gap-x-2 gap-y-1 mb-3 py-2 px-4 bg-destructive/10 rounded-lg text-sm border border-destructive/20">
          <div className="flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 text-destructive shrink-0" />
            <span className="text-foreground font-medium">Local processing failed</span>
          </div>
          <span className="text-muted-foreground">·</span>
          <div className="flex items-center gap-1">
            <Button variant="outline" size="sm" className="h-9 px-3" onClick={handleSwitchToCloud}>
              Use cloud voice
            </Button>
            <Link to="/tips#local-tts" className="text-sm text-primary font-medium hover:underline px-2">
              Troubleshoot
            </Link>
            <button
              onClick={() => setBrowserErrorDismissed(true)}
              className="p-2 min-w-11 min-h-11 flex items-center justify-center text-muted-foreground hover:text-foreground hover:bg-accent rounded-md transition-colors"
              aria-label="Dismiss"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>
      )}

      {/* WASM fallback info banner */}
      {showWasmBanner && (
        <div className="flex flex-wrap items-center justify-center gap-x-2 gap-y-1 mb-3 py-2 px-4 bg-muted rounded-lg text-sm border border-border">
          <div className="flex items-center gap-2">
            <Info className="h-4 w-4 text-muted-foreground shrink-0" />
            <span className="text-foreground font-medium">Using CPU mode, this might be slow</span>
          </div>
          <span className="text-muted-foreground">·</span>
          <div className="flex items-center gap-1">
            <Button variant="outline" size="sm" className="h-9 px-3" onClick={handleSwitchToCloud}>
              Use cloud voice
            </Button>
            <Link to="/tips#local-tts" className="text-sm text-primary font-medium hover:underline px-2">
              Troubleshoot
            </Link>
            <button
              onClick={handleDismissWasm}
              className="p-2 min-w-11 min-h-11 flex items-center justify-center text-muted-foreground hover:text-foreground hover:bg-accent rounded-md transition-colors"
              aria-label="Dismiss"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>
      )}

      {/* Synthesis error banner (non-quota) */}
      {showPlaybackErrorBanner && (
        <div className="flex items-center justify-center gap-2 mb-3 py-2 px-4 bg-destructive/10 rounded-lg text-sm border border-destructive/20">
          <AlertTriangle className="h-4 w-4 text-destructive shrink-0" />
          <span className="text-foreground font-medium">{playbackError}</span>
          <span className="text-muted-foreground">·</span>
          <span className="text-muted-foreground">Try Chrome or Firefox</span>
        </div>
      )}
      {showSynthErrorBanner && (
        <div className="flex items-center justify-center gap-2 mb-3 py-2 px-4 bg-destructive/10 rounded-lg text-sm border border-destructive/20">
          <AlertTriangle className="h-4 w-4 text-destructive shrink-0" />
          <span className="text-foreground font-medium">Audio generation failed</span>
          <span className="text-muted-foreground">·</span>
          <span className="text-muted-foreground">Tap play to retry</span>
          <button
            onClick={() => setSynthErrorDismissed(true)}
            className="ml-2 p-2 min-w-11 min-h-11 flex items-center justify-center text-muted-foreground hover:text-foreground hover:bg-accent rounded-md transition-colors"
            aria-label="Dismiss"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      )}

      <AudioJobBanner job={audioJob} onOpen={onOpenAudioPanel} />

      {/* Playback controls - same layout as progress bar below for alignment */}
      <div className="flex items-center gap-4 mb-3 max-w-2xl mx-auto">
        {/* Left slot: sidebar toggle in compact mode - matches time display width and alignment */}
        {isCompact && (
          <button
            onClick={toggleSidebar}
            aria-label="Toggle sidebar"
            className="relative w-16 h-10 flex items-center justify-end text-muted-foreground hover:text-foreground transition-colors"
          >
            <PanelLeft className="h-5 w-5" />
            <KeyChip shortcut="sidebar" className="-top-2 right-4" />
          </button>
        )}

        {/* Center: playback controls (flex-1 to match progress bar layout) */}
        <div className="flex items-center justify-center gap-4 flex-1">
          <Button
            variant="ghost"
            size="icon"
            className="relative"
            disabled={(currentBlock ?? 0) <= 0 && !isPlaying}
            {...skipBackProps}
          >
            <SkipBack className="h-5 w-5" />
            <KeyChip shortcut="previousBlock" />
          </Button>
          <Button
            variant="secondary"
            size="lg"
            className="relative rounded-full w-14 h-14"
            onClick={isBuffering || isSynthesizing ? onCancelSynthesis : isPlaying ? onPause : handlePlay}
            onMouseEnter={handleSpinnerMouseEnter}
            onMouseLeave={handleSpinnerMouseLeave}
          >
            {isBuffering || isSynthesizing ? (
              isHoveringSpinner ? (
                <Square className="h-5 w-5 fill-current" />
              ) : (
                <Loader2 className="h-6 w-6 animate-spin" />
              )
            ) : isPlaying ? (
              <Pause className="h-6 w-6" />
            ) : (
              <Play className="h-6 w-6 ml-1" />
            )}
            <KeyChip shortcut="playPause" className="-top-2 -right-6" />
          </Button>
          <Button
            variant="ghost"
            size="icon"
            className="relative"
            disabled={(currentBlock ?? 0) >= numBlocks - 1}
            {...skipForwardProps}
          >
            <SkipForward className="h-5 w-5" />
            <KeyChip shortcut="nextBlock" />
          </Button>
        </div>

        {/* Right slot: always render in compact mode to keep layout symmetric */}
        {isCompact && (
          <div className="w-16 h-10 flex items-center justify-start">
            {outliner?.enabled && (
              <button
                onClick={outliner.toggleOutliner}
                aria-label="Toggle outline"
                className="relative text-muted-foreground hover:text-foreground transition-colors"
              >
                <List className="h-5 w-5" />
                <KeyChip shortcut="outliner" />
              </button>
            )}
          </div>
        )}
      </div>

      {/* Progress bar - smooth gradient for large docs, blocky for smaller ones */}
      {/* On hover: swap time displays with block numbers (current / total) */}
      <div className="flex items-center gap-4 max-w-2xl mx-auto">
        <span className="text-sm text-muted-foreground w-16 text-right tabular-nums">
          {isHoveringProgressBar
            ? (isDraggingProgressBar && hoveredBlock !== null ? hoveredBlock + 1 : blockNum)
            : progressDisplay}
        </span>
        {blockStates.length > SMOOTH_THRESHOLD ? (
          <SmoothProgressBar
            blockStates={blockStates}
            currentBlock={currentBlock ?? 0}
            onBlockClick={setCurrentBlock}
            onBlockHover={handleBlockHover}
            visualToAbsolute={visualToAbsolute}
          />
        ) : (
          <BlockyProgressBar
            blockStates={blockStates}
            currentBlock={currentBlock ?? 0}
            onBlockClick={setCurrentBlock}
            onBlockHover={handleBlockHover}
            visualToAbsolute={visualToAbsolute}
          />
        )}
        <span className="text-sm text-muted-foreground w-16 tabular-nums">
          {isHoveringProgressBar ? numBlocks : durationDisplay}
        </span>
      </div>

      {/* Compact: connection status + expand toggle */}
      {isCompact && (
        <div className="flex items-center justify-end gap-2 mt-2 max-w-2xl mx-auto">
          {(isReconnecting || (connectionError && !usageLimitError)) && (
            <span className={`flex items-center gap-1 text-xs ${connectionError ? 'text-destructive' : 'text-yellow-600'}`}>
              <WifiOff className="h-3 w-3" />
              {connectionError || 'Reconnecting...'}
            </span>
          )}
          <Button
            variant="ghost"
            size="sm"
            onClick={() => setIsMobileExpanded(!isMobileExpanded)}
            className="h-6 px-2"
          >
            <ChevronUp className={`h-4 w-4 transition-transform ${isMobileExpanded ? 'rotate-180' : ''}`} />
          </Button>
        </div>
      )}

      {/* Compact expanded: voice, speed, volume - aligned columns */}
      {isCompact && isMobileExpanded && (
        <div className="mt-3 pt-3 border-t border-border/50 max-w-2xl mx-auto space-y-4">
          <div className="flex justify-center">
            <VoicePicker value={voiceSelection} onChange={onVoiceChange} />
          </div>
          {/* All rows use same column widths: w-16 left, flex-1 middle, w-16 right */}
          <div className="flex items-center gap-4">
            <span className="relative text-sm text-muted-foreground font-mono tabular-nums w-16 text-right flex-shrink-0">
              {playbackSpeed.toFixed(1)}x
              <KeyChip shortcut={["speedDown", "speedUp"]} className="-top-5 right-0" />
            </span>
            <Slider
              value={[playbackSpeed]}
              min={0.5}
              max={3}
              step={0.1}
              onValueChange={(values) => onSpeedChange(values[0])}
              className="flex-1"
            />
            <div className="w-16 flex-shrink-0" />
          </div>
          {VOLUME_SETTABLE ? (
            <div className="flex items-center gap-4">
              <div className="relative w-16 flex-shrink-0 flex justify-end">
                <KeyChip shortcut="mute" className="-top-5 right-0" />
                <KeyChip shortcut={["volumeDown", "volumeUp"]} className="-top-5 -right-14" />
                {volume === 0 ? <VolumeX className="h-5 w-5 text-muted-foreground" /> : volume <= 50 ? <Volume1 className="h-5 w-5 text-muted-foreground" /> : <Volume2 className="h-5 w-5 text-muted-foreground" />}
              </div>
              <Slider
                value={[volume]}
                max={100}
                step={1}
                onValueChange={(values) => onVolumeChange(values[0])}
                className="flex-1"
              />
              <div className="w-16 flex-shrink-0 flex justify-end">
                <SettingsDialog size="lg" />
              </div>
            </div>
          ) : (
            <div className="flex justify-end">
              <SettingsDialog size="lg" />
            </div>
          )}
        </div>
      )}

      {/* Desktop: horizontal layout with all controls */}
      {!isCompact && (
        <div className="flex items-center justify-between mt-3 max-w-xl mx-auto">
          <div className="flex items-center gap-4">
            <VoicePicker value={voiceSelection} onChange={onVoiceChange} />
            {(isReconnecting || (connectionError && !usageLimitError)) && (
              <span className={`flex items-center gap-1.5 text-sm ${connectionError ? 'text-destructive' : 'text-yellow-600'}`}>
                <WifiOff className="h-4 w-4" />
                {connectionError || 'Reconnecting...'}
              </span>
            )}
          </div>
          <div className="flex items-center gap-5">
            <div className="relative flex items-center gap-2">
              <KeyChip shortcut={["speedDown", "speedUp"]} className="-top-5 left-0" />
              <span className="text-sm text-muted-foreground font-mono tabular-nums w-16">
                {playbackSpeed.toFixed(1)}x
              </span>
              <Slider
                value={[playbackSpeed]}
                min={0.5}
                max={3}
                step={0.1}
                onValueChange={(values) => onSpeedChange(values[0])}
                className="w-32"
              />
            </div>
            {VOLUME_SETTABLE && (
              <div className="relative flex items-center gap-2">
                <KeyChip shortcut="mute" className="-top-5 left-0" />
                <KeyChip shortcut={["volumeDown", "volumeUp"]} className="-top-5 left-9" />
                {volume === 0 ? <VolumeX className="h-5 w-5 text-muted-foreground" /> : volume <= 50 ? <Volume1 className="h-5 w-5 text-muted-foreground" /> : <Volume2 className="h-5 w-5 text-muted-foreground" />}
                <Slider
                  value={[volume]}
                  max={100}
                  step={1}
                  onValueChange={(values) => onVolumeChange(values[0])}
                  className="w-32"
                />
              </div>
            )}
            <SettingsDialog />
          </div>
        </div>
      )}

    </div>
  );
});

export { SoundControl };
