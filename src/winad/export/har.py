"""HAR 1.2 from the store, for Chrome/Edge DevTools (Network > Import HAR), Charles, Fiddler.

Each redirect hop is its own entry, linked by redirectURL, as Chrome exports them. Timings come
from CDP's ResourceTiming the way DevTools computes them. Bodies are included when captured
(base64 for binary); otherwise a comment gives the size and hash. WinAd's own fields are
underscore-prefixed, which HAR tools ignore: _vendor, _category, _adContext, _targetType,
_resourceType, _initiator, _error, _webSocketMessages.
"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from winad import __version__
from winad.storage.db import Store


def _iso(ts: float | None) -> str:
    when = datetime.fromtimestamp(ts or 0, UTC)
    return when.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _header_list(raw: str | None) -> list[dict[str, str]]:
    if not raw:
        return []
    headers = json.loads(raw)
    out = []
    for name, value in headers.items():
        for part in str(value).split("\n"):  # repeated headers arrive newline-joined
            out.append({"name": name, "value": part})
    return out


def _cookies(header_value: str | None, response: bool) -> list[dict[str, Any]]:
    if not header_value:
        return []
    cookies = []
    if response:
        for line in header_value.split("\n"):
            pair = line.split(";", 1)[0]
            if "=" in pair:
                name, value = pair.split("=", 1)
                cookies.append({"name": name.strip(), "value": value.strip()})
    else:
        for pair in header_value.split(";"):
            if "=" in pair:
                name, value = pair.split("=", 1)
                cookies.append({"name": name.strip(), "value": value.strip()})
    return cookies


def _timings(timing: dict[str, Any] | None, total: float) -> dict[str, float]:
    """DevTools' HAR timing breakdown from CDP ResourceTiming (ms relative to requestTime)."""
    if not timing:
        return {
            "blocked": -1,
            "dns": -1,
            "connect": -1,
            "ssl": -1,
            "send": 0,
            "wait": max(total, 0),
            "receive": 0,
        }

    def span(start: str, end: str) -> float:
        a, b = timing.get(start, -1), timing.get(end, -1)
        return round(b - a, 3) if a is not None and b is not None and a >= 0 and b >= 0 else -1

    firsts = [timing.get(k, -1) for k in ("dnsStart", "connectStart", "sendStart")]
    starts = [v for v in firsts if v is not None and v >= 0]
    blocked = round(min(starts), 3) if starts else -1
    send = max(span("sendStart", "sendEnd"), 0)
    wait = max(span("sendEnd", "receiveHeadersEnd"), 0)
    headers_end = timing.get("receiveHeadersEnd", -1) or -1
    receive = max(round(total - headers_end, 3), 0) if headers_end >= 0 else 0
    return {
        "blocked": blocked,
        "dns": span("dnsStart", "dnsEnd"),
        "connect": span("connectStart", "connectEnd"),
        "ssl": span("sslStart", "sslEnd"),
        "send": send,
        "wait": wait,
        "receive": receive,
    }


def _content(body: dict[str, Any] | None, mime: str | None, size: int | None) -> dict[str, Any]:
    content: dict[str, Any] = {"size": size or 0, "mimeType": mime or "x-unknown"}
    if body is None:
        return content
    data = body.get("data")
    if data is None:
        if body.get("error"):
            content["comment"] = f"body not captured: {body['error']}"
        elif body.get("sha256"):
            content["comment"] = f"body not kept: {body.get('size')} bytes, sha256 {body['sha256']}"
        return content
    is_text = not body.get("base64")
    if is_text:
        try:
            content["text"] = data.decode("utf-8")
        except UnicodeDecodeError:
            is_text = False
    if not is_text:
        content["text"] = base64.b64encode(data).decode("ascii")
        content["encoding"] = "base64"
    if body.get("truncated"):
        content["comment"] = "truncated at the capture cap"
    content["size"] = max(content["size"], len(data))
    return content


def build_har(
    store: Store,
    session_id: int,
    *,
    vendor: str | None = None,
    category: str | None = None,
    since: float | None = None,
    include_all: bool = False,
) -> dict[str, Any]:
    """A HAR for one session. Default: ad traffic (classified or from the ad page)."""
    where: list[str] = ["r.session_id = ?"]
    args: list[Any] = [session_id]
    if not include_all:
        where.append("(q.category IS NOT NULL OR q.ad_context = 1)")
    if vendor:
        where.append("q.vendor LIKE ?")
        args.append(f"%{vendor}%")
    if category:
        where.append("q.category = ?")
        args.append(category)
    if since is not None:
        where.append("q.wall_time >= ?")
        args.append(since)
    rows = store.db.execute(
        f"""SELECT q.*, t.type AS target_type FROM requests q
            JOIN runs r ON r.id = q.run_id
            LEFT JOIN targets t ON t.run_id = q.run_id AND t.cdp_session_id = q.cdp_session_id
            WHERE {" AND ".join(where)} ORDER BY q.wall_time, q.id""",
        args,
    ).fetchall()
    return {
        "log": {
            "version": "1.2",
            "creator": {"name": "WinAd", "version": __version__},
            "pages": [],
            "entries": [_entry(store, row) for row in rows],
            "comment": f"WinAd session {session_id}",
        }
    }


def _entry(store: Store, q: Any) -> dict[str, Any]:
    headers = {
        (h["direction"], h["source"]): h["headers"]
        for h in store.db.execute("SELECT * FROM headers WHERE request_row = ?", (q["id"],))
    }
    bodies = {b["direction"]: b for b in store.bodies(q["id"])}
    req_raw = headers.get(("request", "raw")) or headers.get(("request", "main"))
    resp_raw = headers.get(("response", "raw")) or headers.get(("response", "main"))
    req_headers = _header_list(req_raw)
    resp_headers = _header_list(resp_raw)
    lookup = lambda hs, name: next((h["value"] for h in hs if h["name"].lower() == name), None)  # noqa: E731
    total = q["duration_ms"] if q["duration_ms"] is not None else 0
    protocol = (q["protocol"] or "http/1.1").upper().replace("H2", "HTTP/2").replace("H3", "HTTP/3")

    request: dict[str, Any] = {
        "method": q["method"] or "GET",
        "url": q["url"],
        "httpVersion": protocol,
        "cookies": _cookies(lookup(req_headers, "cookie"), response=False),
        "headers": req_headers,
        "queryString": [{"name": k, "value": v} for k, v in parse_qsl(urlsplit(q["url"]).query, keep_blank_values=True)],
        "headersSize": -1,
        "bodySize": q["request_body_size"] if q["request_body_size"] is not None else (0 if not q["has_post_data"] else -1),
    }  # fmt: skip
    req_body = bodies.get("request")
    if req_body is not None and req_body.get("data") is not None:
        request["postData"] = {
            "mimeType": lookup(req_headers, "content-type") or "application/octet-stream",
            "text": req_body["data"].decode("utf-8", "replace"),
        }
    entry: dict[str, Any] = {
        "startedDateTime": _iso(q["wall_time"]),
        "time": total,
        "request": request,
        "response": {
            "status": q["status"] or 0,
            "statusText": q["status_text"] or "",
            "httpVersion": protocol,
            "cookies": _cookies(
                "\n".join(h["value"] for h in resp_headers if h["name"].lower() == "set-cookie"),
                response=True,
            ),
            "headers": resp_headers,
            "content": _content(bodies.get("response"), q["mime_type"], q["data_length"]),
            "redirectURL": q["redirect_url"] or "",
            "headersSize": -1,
            "bodySize": q["encoded_data_length"] if q["encoded_data_length"] is not None else -1,
        },
        "cache": {},
        "timings": _timings(json.loads(q["timing"]) if q["timing"] else None, total),
        "_vendor": q["vendor"],
        "_category": q["category"],
        "_adContext": bool(q["ad_context"]),
        "_targetType": q["target_type"],
        "_resourceType": (q["resource_type"] or "other").lower(),
    }
    if q["remote_ip"]:
        entry["serverIPAddress"] = q["remote_ip"]
    if q["initiator"]:
        entry["_initiator"] = json.loads(q["initiator"])
    if q["error_text"]:
        entry["_error"] = q["error_text"]
    if q["kind"] == "websocket":
        entry["_resourceType"] = "websocket"
        entry["_webSocketMessages"] = [
            {"type": "send" if f["direction"] == "sent" else "receive", "time": f["ts"], "opcode": f["opcode"], "data": f["payload"] or ""}
            for f in store.db.execute(
                "SELECT * FROM websocket_frames WHERE run_id = ? AND request_id = ? ORDER BY id",
                (q["run_id"], q["request_id"]),
            )
        ]  # fmt: skip
    return entry
