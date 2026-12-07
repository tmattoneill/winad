import { describe, expect, it } from "vitest";
import { EMPTY_DRAFT, draftRule } from "./ruleDraft";
import { splitLines, splitList } from "./util";

const draft = (fields: Record<string, string>) => ({ ...EMPTY_DRAFT, vendor: "Zed", fields });

describe("new rule form", () => {
  it("splits host suffixes on commas and spaces", () => {
    expect(draftRule(draft({ host_suffix: "zed.example, zed.net  zed.io" })).match).toEqual({
      host_suffix: ["zed.example", "zed.net", "zed.io"],
    });
    expect(draftRule(draft({ host_suffix: "zed.example" })).match).toEqual({ host_suffix: "zed.example" });
  });

  it("keeps a comma inside a query value", () => {
    expect(draftRule(draft({ query_contains: "sizes=300x250,728x90" })).match).toEqual({ query_contains: "sizes=300x250,728x90" });
  });

  it("takes one value per line for the substring fields", () => {
    const rule = draftRule(draft({ query_contains: "pid=1\nsizes=300x250,728x90\n\n  slot=a b  ", host_contains: "zed", path_contains: "/a,b\n/c" }));
    expect(rule.match).toEqual({
      query_contains: ["pid=1", "sizes=300x250,728x90", "slot=a b"],
      host_contains: "zed",
      path_contains: ["/a,b", "/c"],
    });
  });

  it("leaves a regex whole", () => {
    expect(draftRule(draft({ path_regex: "/v[12]/bid,x" })).match).toEqual({ path_regex: "/v[12]/bid,x" });
  });

  it("drops a field with nothing in it", () => {
    expect(draftRule(draft({ host_suffix: "  ", query_contains: "\n \n" })).match).toEqual({});
  });
});

describe("list helpers", () => {
  it("splitLines keeps commas and inner spaces, drops blanks and CRLF", () => {
    expect(splitLines("a,b\r\n\r\n c d \n")).toEqual(["a,b", "c d"]);
  });

  it("splitList still splits on commas and white space", () => {
    expect(splitList("a.com, b.com\nc.com")).toEqual(["a.com", "b.com", "c.com"]);
  });
});
