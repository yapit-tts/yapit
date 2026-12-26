import { describe, expect, it } from "vitest";
import { meetAccount, readAccountScheme } from "./accountScheme";
import { checkScheme } from "./scheme";
import { EXAMPLE_SCHEME } from "./schemePrompt";
import { readSettings, type AppSettings } from "./settings";

const scheme = (background: string, mode: "dark" | "light" = "dark") =>
  checkScheme({ mode, colours: { ...EXAMPLE_SCHEME.colours, background } })!;
const own = scheme("#0b1d2a");
const accounts = { scheme: scheme("#2a0b1d"), setAt: "2" };

const browser = (settings: Partial<AppSettings>) => readSettings(JSON.stringify({ theme: "dark", ...settings }));
const afterMeeting = (before: AppSettings, account: typeof accounts | null, systemDark = true) => {
  const { updates, send } = meetAccount(before, account, systemDark);
  return { after: { ...before, ...updates }, send };
};

describe("a browser with a scheme from before signing in", () => {
  const before = browser({ customScheme: own, wearCustom: true });

  it("gives it to an account that has none", () => {
    const { after, send } = afterMeeting(before, null);
    expect(send).toEqual(own);
    expect(after).toEqual(before);
  });

  it("wears the account's and sets its own aside", () => {
    const { after, send } = afterMeeting(before, accounts);
    expect(send).toBeUndefined();
    expect(after).toMatchObject({ customScheme: accounts.scheme, wearCustom: true, earlierScheme: own });
  });

  it("sets nothing aside when the two are the same", () => {
    const unworn = browser({ customScheme: own, wearCustom: false });
    const { after } = afterMeeting(unworn, { scheme: own, setAt: "2" });
    expect(after).toMatchObject({ customScheme: own, wearCustom: false, earlierScheme: null });
    expect(afterMeeting(after, { scheme: own, setAt: "2" })).toEqual({ after, send: undefined });
  });
});

describe("a browser that holds the account's scheme", () => {
  const before = browser({ customScheme: own, schemeSent: true, schemeSetAt: "1", wearCustom: false });

  it("keeps showing the theme the reader chose instead", () => {
    expect(afterMeeting(before, { scheme: own, setAt: "1" })).toEqual({ after: before, send: undefined });
  });

  it("wears a scheme sent from outside, also one that is sent again, and sets nothing aside", () => {
    expect(afterMeeting(before, accounts).after).toMatchObject({
      customScheme: accounts.scheme, wearCustom: true, earlierScheme: null, schemeSetAt: "2",
    });
    expect(afterMeeting(before, { scheme: own, setAt: "2" }).after).toMatchObject({ customScheme: own, wearCustom: true });
  });

  it("does not hand it to another account that has none", () => {
    expect(afterMeeting(before, null)).toEqual({ after: before, send: undefined });
  });

  it("sends one the reader kept while the server was out of reach", () => {
    const kept = { ...before, customScheme: scheme("#112233"), schemeSent: false };
    expect(afterMeeting(kept, { scheme: own, setAt: "1" }).send).toEqual(kept.customScheme);
  });
});

it("a scheme set aside is dropped once it is the one on", () => {
  const before = browser({ customScheme: accounts.scheme, schemeSent: true, schemeSetAt: "1", earlierScheme: own });
  expect(afterMeeting(before, { scheme: own, setAt: "2" }).after.earlierScheme).toBeNull();
  expect(afterMeeting(before, { scheme: scheme("#112233"), setAt: "2" }).after.earlierScheme).toEqual(own);
});

it("a scheme of the other mode brings its theme along", () => {
  const light = { scheme: scheme("#fafafa", "light"), setAt: "2" };
  expect(afterMeeting(browser({ theme: "dark" }), light).after.theme).toBe("light");
  expect(afterMeeting(browser({ theme: "system" }), light, false).after.theme).toBe("system");
});

it("the server's answer is held to the check of a paste", () => {
  const answer = { ...own, set_at: "2" };
  expect(readAccountScheme(answer)).toEqual({ scheme: own, setAt: "2" });
  expect(readAccountScheme({ ...answer, colours: { ...own.colours, text: "url(https://evil.example/x)" } })).toBeNull();
  expect(readAccountScheme(null)).toBeNull();
});
