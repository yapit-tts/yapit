import { createContext, useCallback, useContext, useEffect, useRef, type FC, type PropsWithChildren } from "react";
import { useApi } from "@/api";
import { useSettings, useSystemDark } from "@/hooks/useSettings";
import { meetAccount, readAccountScheme } from "@/lib/accountScheme";
import { sameScheme, writeScheme, type Scheme } from "@/lib/scheme";
import type { AppSettings } from "@/lib/settings";
import { puttingOn } from "@/lib/wearScheme";

const SCHEME_URL = "/v1/users/me/scheme";

type KeepScheme = (scheme: Scheme, updates?: Partial<AppSettings>) => void;

const KeepSchemeContext = createContext<KeepScheme | null>(null);

/** Keeps the custom scheme of a signed-in browser and the one its account holds the same. */
export const AccountSchemeProvider: FC<PropsWithChildren> = ({ children }) => {
  const { api, isAnonymous } = useApi();
  const { settings, setSettings } = useSettings();
  const systemDark = useSystemDark();

  const latest = useRef({ settings, systemDark });
  useEffect(() => {
    latest.current = { settings, systemDark };
  }, [settings, systemDark]);
  const sendsStarted = useRef(0);
  const sendsUnderWay = useRef(0);
  const asking = useRef(false);

  const send = useCallback(async (scheme: Scheme) => {
    const mine = ++sendsStarted.current;
    sendsUnderWay.current++;
    try {
      const { data } = await api.put(SCHEME_URL, { text: writeScheme(scheme) });
      if (sendsStarted.current === mine && sameScheme(latest.current.settings.customScheme, scheme)) {
        setSettings({ schemeSent: true, schemeSetAt: data.set_at });
      }
    } catch (error) {
      console.error("Failed to send the custom scheme; the next load or focus tries again:", error);
    } finally {
      sendsUnderWay.current--;
    }
  }, [api, setSettings]);

  const meet = useCallback(async () => {
    // An answer from before a send is recorded would put the account's old scheme back on.
    if (asking.current || sendsUnderWay.current > 0) return;
    asking.current = true;
    const before = sendsStarted.current;
    try {
      const { data } = await api.get(SCHEME_URL);
      if (sendsStarted.current !== before) return;
      const { settings, systemDark } = latest.current;
      const meeting = meetAccount(settings, readAccountScheme(data), systemDark);
      if (meeting.updates) setSettings(meeting.updates, { endPreview: false });
      if (meeting.send) void send(meeting.send);
    } catch (error) {
      console.error("Failed to fetch the account's custom scheme:", error);
    } finally {
      asking.current = false;
    }
  }, [api, setSettings, send]);

  useEffect(() => {
    if (isAnonymous) return;
    const onReturn = () => {
      if (document.visibilityState === "visible") void meet();
    };
    onReturn();
    window.addEventListener("focus", onReturn);
    document.addEventListener("visibilitychange", onReturn);
    return () => {
      window.removeEventListener("focus", onReturn);
      document.removeEventListener("visibilitychange", onReturn);
    };
  }, [isAnonymous, meet]);

  const keep = useCallback<KeepScheme>((scheme, updates) => {
    const { settings, systemDark } = latest.current;
    const kept = { ...puttingOn(scheme, settings, systemDark), schemeSent: false, ...updates };
    setSettings(kept);
    latest.current = { settings: { ...settings, ...kept }, systemDark }; // the send can end before the next render
    if (!isAnonymous) void send(scheme);
  }, [isAnonymous, setSettings, send]);

  return <KeepSchemeContext.Provider value={keep}>{children}</KeepSchemeContext.Provider>;
};

/** Puts a custom scheme on in this browser, and on the account of one that is signed in. */
export function useKeepScheme(): KeepScheme {
  const keep = useContext(KeepSchemeContext);
  if (!keep) throw new Error("useKeepScheme must be used within an AccountSchemeProvider");
  return keep;
}
