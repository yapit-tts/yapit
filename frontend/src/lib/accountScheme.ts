import { checkScheme, sameScheme, type Scheme } from "@/lib/scheme";
import type { AppSettings } from "@/lib/settings";
import { puttingOn } from "@/lib/wearScheme";

export interface AccountScheme {
  scheme: Scheme;
  setAt: string;
}

/** Holds the server's answer to the check of a paste; null when the account has no scheme, or none that passes. */
export function readAccountScheme(data: unknown): AccountScheme | null {
  const scheme = checkScheme(data);
  const setAt = (data as { set_at?: unknown } | null)?.set_at;
  return scheme && typeof setAt === "string" ? { scheme, setAt } : null;
}

export interface Meeting {
  updates?: Partial<AppSettings>;
  /** This browser's scheme, for the account to take. */
  send?: Scheme;
}

/** What this browser does about the scheme its account holds. */
export function meetAccount(settings: AppSettings, account: AccountScheme | null, systemDark: boolean): Meeting {
  const { customScheme, schemeSent, schemeSetAt } = settings;
  const unsent = schemeSent ? null : customScheme;

  if (!account || account.setAt === schemeSetAt) return unsent ? { send: unsent } : {};

  const taken = { schemeSent: true, schemeSetAt: account.setAt };
  if (unsent && sameScheme(unsent, account.scheme)) return { updates: taken };
  return {
    updates: {
      ...puttingOn(account.scheme, settings, systemDark),
      ...taken,
      ...(unsent && { earlierScheme: unsent }),
    },
  };
}
