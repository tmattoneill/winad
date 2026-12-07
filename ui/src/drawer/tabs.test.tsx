import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { RequestDetail } from "../api/core";
import { HeadersTab } from "./tabs";

afterEach(() => cleanup());

function detailWith(response: Record<string, string>): RequestDetail {
  return {
    request: { id: 1, url: "https://x.test/", method: "GET", status: 200, status_text: "OK", kind: "http", ad_context: false },
    target: null,
    // The server passes the stored headers through: a header sent several times arrives as one
    // string with the values joined by a newline (the way CDP reports it).
    headers: { request: {}, response: { main: { headers: response, extra: null } } },
  } as unknown as RequestDetail;
}

describe("HeadersTab", () => {
  it("shows each value of a repeated header on its own line, unchanged", () => {
    const first = "id=1; Path=/; Secure";
    const second = "ab=2; Path=/; Max-Age=60; SameSite=None";
    const { container } = render(<HeadersTab d={detailWith({ "set-cookie": `${first}\n${second}`, "content-type": "text/html" })} />);
    const lines = container.querySelectorAll(".headers .kv-row dd .header-line");
    expect([...lines].map((el) => el.textContent)).toEqual([first, second, "text/html"]);
    const cookie = screen.getByText("set-cookie").closest(".kv-row");
    expect(cookie?.querySelectorAll(".header-line")).toHaveLength(2);
    const type = screen.getByText("content-type").closest(".kv-row");
    expect(type?.querySelectorAll(".header-line")).toHaveLength(1);
  });

  it("counts every line, as DevTools and HAR do", () => {
    render(<HeadersTab d={detailWith({ "set-cookie": "a=1\nb=2\nc=3", server: "nginx" })} />);
    const heading = screen.getByRole("heading", { name: /Response headers/ });
    expect(heading.textContent).toContain("4");
  });

  it("keeps an empty value as one empty line", () => {
    const { container } = render(<HeadersTab d={detailWith({ "x-empty": "" })} />);
    expect(container.querySelectorAll(".headers .header-line")).toHaveLength(1);
  });
});
