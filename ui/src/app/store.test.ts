import { beforeEach, describe, expect, it } from "vitest";
import { useScope } from "./store";

const initial = useScope.getState();

beforeEach(() => useScope.setState({ ...initial, session: 7, screen: "console" }, true));

describe("switching session", () => {
  it("closes the request the old session had open", () => {
    useScope.getState().openRequest(1234);
    useScope.getState().setSession(9);
    const s = useScope.getState();
    expect(s.session).toBe(9);
    expect(s.drawer.row).toBeNull();
  });

  it("closes a pinned drawer's request too, and keeps the pin for the next one", () => {
    useScope.getState().togglePin();
    useScope.getState().openRequest(1234);
    useScope.getState().setSession(9);
    expect(useScope.getState().drawer).toEqual({ row: null, pinned: true });
  });

  it("clears the old session's selection and query feedback", () => {
    useScope.setState({ run: 3, auction: "abc", feedback: { text: "12 messages", errors: [] } });
    useScope.getState().setSession(9);
    const s = useScope.getState();
    expect([s.run, s.auction, s.feedback.text]).toEqual([null, null, null]);
  });

  it("leaves everything alone when the session stays the same", () => {
    useScope.getState().openRequest(1234);
    useScope.getState().setSession(7);
    expect(useScope.getState().drawer.row).toBe(1234);
  });

  it("does the same when the URL changes the session (back button, pasted link)", () => {
    useScope.getState().togglePin();
    useScope.getState().openRequest(1234);
    useScope.getState().setRoute({ session: 9, screen: "console", q: "", run: null, auction: null });
    expect(useScope.getState().drawer).toEqual({ row: null, pinned: true });
  });

  it("keeps a pinned request when only the screen changes in the same session", () => {
    useScope.getState().togglePin();
    useScope.getState().openRequest(1234);
    useScope.getState().setRoute({ session: 7, screen: "brief", q: "", run: null, auction: null });
    expect(useScope.getState().drawer.row).toBe(1234);
  });
});
