import { cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { Body } from "../api/core";
import { bodyView, prettyJson } from "./body";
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
