import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { MUTES_KEY, addMute, loadMutes, removeMute, resetMutesCache, saveMutes } from "./mutes";

const f = { id: "bidder.silent:bidders", rule: "bidder.silent", subject: "bidders" };

beforeEach(() => {
  window.localStorage.clear();
  resetMutesCache();
});
afterEach(() => window.localStorage.clear());

describe("mute storage", () => {
  it("stores a mute per rule and subject with its reason", () => {
    const mutes = addMute({}, f, "  known: test bidders  ", 1000);
    expect(mutes).toEqual({
      "bidder.silent:bidders": { id: f.id, rule: "bidder.silent", subject: "bidders", reason: "known: test bidders", at: 1000 },
    });
    expect(saveMutes(mutes)).toBe(true);
    expect(JSON.parse(window.localStorage.getItem(MUTES_KEY) ?? "{}")[f.id].reason).toBe("known: test bidders");
    expect(loadMutes()).toEqual(mutes);
  });

  it("unmutes without touching other mutes", () => {
    const other = { id: "bid.late:OneTag", rule: "bid.late", subject: "OneTag" };
    const both = addMute(addMute({}, f, "a"), other, "b");
    const left = removeMute(both, f.id);
    expect(Object.keys(left)).toEqual([other.id]);
    expect(Object.keys(both)).toHaveLength(2); // not mutated
  });

  it("survives bad or blocked storage", () => {
    window.localStorage.setItem(MUTES_KEY, "{not json");
    expect(loadMutes()).toEqual({});
    window.localStorage.setItem(MUTES_KEY, JSON.stringify({ x: { nope: 1 }, [f.id]: { id: f.id, rule: f.rule, subject: f.subject } }));
    expect(loadMutes()).toEqual({ [f.id]: { id: f.id, rule: f.rule, subject: f.subject, reason: "" } });
    const blocked = {
      getItem: () => {
        throw new Error("blocked");
      },
      setItem: () => {
        throw new Error("blocked");
      },
    } as unknown as Storage;
    expect(loadMutes(blocked)).toEqual({});
    expect(saveMutes({}, blocked)).toBe(false);
    expect(saveMutes({}, null)).toBe(false);
  });
});
