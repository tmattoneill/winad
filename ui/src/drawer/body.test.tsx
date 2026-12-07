import { cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { Body } from "../api/core";
import { bodyView, prettyAny, prettyJson } from "./body";
import { BodyBlock } from "./tabs";
import { timingPhases } from "./timing";

afterEach(() => cleanup());

const body = (over: Partial<Body>): Body => ({
  mime_type: "text/plain",
  size: 10,
  sha256: null,
  blob_sha256: null,
  truncated: false,
  error: null,
  is_image: false,
  encoding: "text",
  text: "",
  base64: null,
  clipped: false,
  ...over,
});

describe("bodyView", () => {
  it("pretty-prints JSON whatever the declared type", () => {
    expect(bodyView(body({ text: '{"a":1}' }))).toEqual({ kind: "json", text: '{\n  "a": 1\n}' });
    expect(prettyJson("not json")).toBeNull();
  });

  it("keeps markup as text", () => {
    expect(bodyView(body({ mime_type: "text/html", text: "<html></html>" }))).toMatchObject({ kind: "text", language: "html" });
    expect(bodyView(body({ mime_type: "application/xml", text: "<VAST/>" }))).toMatchObject({ kind: "text", language: "xml" });
  });

  it("shows images from the blob store, SVG with its source as text", () => {
    expect(bodyView(body({ is_image: true, mime_type: "image/png", blob_sha256: "ab", encoding: "base64" }))).toEqual({
      kind: "image",
      sha256: "ab",
      mime: "image/png",
    });
    expect(bodyView(body({ is_image: true, mime_type: "image/svg+xml", blob_sha256: "ab", encoding: "text", text: "<svg/>" }))).toEqual({
      kind: "image",
      sha256: "ab",
      mime: "image/svg+xml",
      text: "<svg/>",
    });
    // no blob, no image: an SVG body that was not stored stays text
    expect(bodyView(body({ is_image: true, mime_type: "image/svg+xml", blob_sha256: null, encoding: "text", text: "<svg/>" })).kind).toBe("text");
  });

  it("describes missing and binary bodies", () => {
    expect(bodyView(null).kind).toBe("empty");
    expect(bodyView(body({ encoding: "none", text: null, error: "evicted" }))).toEqual({ kind: "empty", note: "Not captured: evicted" });
    expect(bodyView(body({ encoding: "base64", text: null, base64: "AA==" })).kind).toBe("binary");
  });
});

describe("prettyJson", () => {
  it("re-indents like JSON.stringify with two spaces", () => {
    expect(prettyJson('{"a":1,"b":[1,2,{"c":null}],"d":"x"}')).toBe(
      '{\n  "a": 1,\n  "b": [\n    1,\n    2,\n    {\n      "c": null\n    }\n  ],\n  "d": "x"\n}',
    );
    expect(prettyJson(" \n[true,false]\n ")).toBe("[\n  true,\n  false\n]");
  });

  it("lays out ordinary documents exactly as JSON.stringify does", () => {
    const doc = {
      id: "abc",
      imp: [{ banner: { format: [{ w: 300, h: 250 }], pos: 1 }, ext: { prebid: {}, bidder: { a: [] } } }],
      site: { page: "https://example.com/a?b=1&c=ü", keywords: "x, y: z {w}", cat: null, ok: true },
      tmax: 1500.5,
    };
    expect(prettyJson(JSON.stringify(doc))).toBe(JSON.stringify(doc, null, 2));
    expect(prettyJson(JSON.stringify(doc, null, 4))).toBe(JSON.stringify(doc, null, 2));
  });

  it("copies numbers verbatim: big integers, trailing zeros, exponents", () => {
    expect(prettyJson('{"id":9007199254740993,"cpm":1.50,"x":1E+2,"y":-0.0}')).toBe(
      '{\n  "id": 9007199254740993,\n  "cpm": 1.50,\n  "x": 1E+2,\n  "y": -0.0\n}',
    );
    expect(prettyJson("[12345678901234567890123]")).toBe("[\n  12345678901234567890123\n]");
  });

  it("keeps keys in the order they arrived, numeric ones too", () => {
    expect(prettyJson('{"b":1,"2":2,"a":3,"1":4}')).toBe('{\n  "b": 1,\n  "2": 2,\n  "a": 3,\n  "1": 4\n}');
  });

  it("keeps a duplicated key, which is a wrapper bug worth seeing", () => {
    expect(prettyJson('{"a":1,"a":2}')).toBe('{\n  "a": 1,\n  "a": 2\n}');
  });

  it("copies strings verbatim: escaped quotes, backslashes, unicode escapes, inner punctuation", () => {
    const key = String.raw`"k\"q"`;
    const value = String.raw`"say \"hi\" \\ é 😀  {,:} [x]"`;
    expect(prettyJson(`{${key}:${value}}`)).toBe(`{\n  ${key}: ${value}\n}`);
    expect(prettyJson(String.raw`["A","\/","\n"]`)).toBe(String.raw`[
  "A",
  "\/",
  "\n"
]`);
  });

  it("writes empty objects and arrays on one line, nested or spaced", () => {
    expect(prettyJson('{"a":{},"b":[],"c":[{}],"d":{"e":[ ]}, "f": { }}')).toBe(
      '{\n  "a": {},\n  "b": [],\n  "c": [\n    {}\n  ],\n  "d": {\n    "e": []\n  },\n  "f": {}\n}',
    );
    expect(prettyJson("{}")).toBe("{}");
    expect(prettyJson("[ ]")).toBe("[]");
  });

  it("returns null when the text is not well-formed JSON", () => {
    expect(prettyJson("not json")).toBeNull();
    expect(prettyJson('{"a":1,}')).toBeNull();
    expect(prettyJson('{"a":1')).toBeNull();
    expect(prettyJson("[1 2]")).toBeNull();
    expect(prettyJson("{'a':1}")).toBeNull();
    expect(prettyJson("")).toBeNull();
  });

  it("shows a body with a repeated key or a big ID as it arrived", () => {
    const view = bodyView(body({ text: '{"adId":9007199254740993,"cpm":1.50,"cpm":2}' }));
    expect(view).toEqual({ kind: "json", text: '{\n  "adId": 9007199254740993,\n  "cpm": 1.50,\n  "cpm": 2\n}' });
  });

  it("keeps a large string-typed value as given when prettyAny gets text", () => {
    expect(prettyAny('{"id":12345678901234567890}')).toBe('{\n  "id": 12345678901234567890\n}');
    expect(prettyAny("plain")).toBe("plain");
  });
});

describe("BodyBlock", () => {
  it("never renders captured HTML as markup", () => {
    const html = '<html><script>window.fired=1</script><img src="https://pixel.example/p.gif"><b>bold</b></html>';
    const { container } = render(<BodyBlock label="Response body" body={body({ mime_type: "text/html", text: html })} />);
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("b")).toBeNull();
    expect(container.querySelector("pre")?.textContent).toBe(html);
  });

  it("renders image bodies from /api/blobs", () => {
    const { container } = render(
      <BodyBlock label="Response body" body={body({ is_image: true, mime_type: "image/png", blob_sha256: "abc", encoding: "base64" })} />,
    );
    expect(container.querySelector("img")?.getAttribute("src")).toBe("/api/blobs/abc");
  });

  it("renders SVG bodies only as an <img>, with the markup as text", () => {
    const svg = '<svg xmlns="http://www.w3.org/2000/svg" onload="window.fired=1"><script>window.fired=2</script></svg>';
    const { container } = render(
      <BodyBlock label="Response body" body={body({ is_image: true, mime_type: "image/svg+xml", blob_sha256: "abc", encoding: "text", text: svg })} />,
    );
    expect(container.querySelector("img")?.getAttribute("src")).toBe("/api/blobs/abc");
    expect(container.querySelector("svg")).toBeNull();
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("iframe, object, embed")).toBeNull();
    expect(container.querySelector("pre")?.textContent).toBe(svg);
  });
});

describe("timingPhases", () => {
  it("builds DevTools-style phases", () => {
    const phases = timingPhases(
      { requestTime: 1, dnsStart: 2, dnsEnd: 5, connectStart: 5, connectEnd: 20, sslStart: 10, sslEnd: 20, sendStart: 21, sendEnd: 22, receiveHeadersEnd: 80 },
      100,
    );
    expect(phases.map((p) => [p.name, p.ms])).toEqual([
      ["Queued / stalled", 2],
      ["DNS", 3],
      ["Connect", 5],
      ["TLS", 10],
      ["Send", 1],
      ["Waiting (TTFB)", 58],
      ["Download", 20],
    ]);
  });

  it("skips phases that did not happen", () => {
    const phases = timingPhases({ dnsStart: -1, dnsEnd: -1, connectStart: -1, connectEnd: -1, sendStart: 0, sendEnd: 1, receiveHeadersEnd: 9 }, null);
    expect(phases.map((p) => p.name)).toEqual(["Send", "Waiting (TTFB)"]);
  });
});
