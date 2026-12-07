"""enrichment's one network call site: redirects and errors. A fake transport stands in for the
network, so nothing here makes a request.
"""

from __future__ import annotations

import http.client
import io
import urllib.request
import urllib.response
from email.message import Message
from typing import Any

import pytest

from winad.enrich.http import Response, build_opener, fetch

pytestmark = pytest.mark.usefixtures("no_network")

KEYED = {"Authorization": "Bearer secret-token", "X-Api-Key": "secret-key", "Cookie": "s=1"}
KEY_HEADERS = {"authorization", "x-api-key", "cookie"}


class FakeTransport(urllib.request.HTTPHandler, urllib.request.HTTPSHandler):
    """Answers every http and https request from `redirects` (URL -> Location) or with 200,
    and records the headers each request carried."""

    def __init__(self, redirects: dict[str, str]) -> None:
        self.redirects = redirects
        self.seen: list[dict[str, str]] = []

    def _answer(self, req: urllib.request.Request) -> urllib.response.addinfourl:
        self.seen.append({k.lower(): v for k, v in req.header_items()})
        location = self.redirects.get(req.full_url)
        headers = Message()
        if location:
            headers["Location"] = location
        resp = urllib.response.addinfourl(
            io.BytesIO(b"ok"), headers, req.full_url, 302 if location else 200
        )
        resp.msg = "Found" if location else "OK"  # type: ignore[attr-defined]
        return resp

    http_open = https_open = _answer  # type: ignore[assignment]


def run(start: str, location: str) -> tuple[Response, FakeTransport]:
    transport = FakeTransport({start: location})
    return fetch(start, KEYED, opener=build_opener(transport)), transport


def test_keys_do_not_follow_a_redirect_to_another_host() -> None:
    resp, transport = run("https://api.example/v2", "https://elsewhere.example/v2")
    assert resp.status == 200 and resp.final_url == "https://elsewhere.example/v2"
    first, second = transport.seen
    assert set(first) >= KEY_HEADERS
    assert not KEY_HEADERS & set(second)
    assert second["user-agent"].startswith("winad/")  # the plain headers still go


def test_keys_stay_on_a_redirect_within_the_same_origin() -> None:
    _, transport = run("https://api.example/v2", "https://api.example/v3")
    first, second = transport.seen
    assert second["authorization"] == first["authorization"] == KEYED["Authorization"]
    assert second["x-api-key"] == KEYED["X-Api-Key"]


def test_keys_do_not_follow_a_downgrade_to_plain_http() -> None:
    _, transport = run("https://api.example/v2", "http://api.example/v2")
    assert not KEY_HEADERS & set(transport.seen[1])


def test_keys_do_not_follow_a_redirect_to_another_port() -> None:
    _, transport = run("https://api.example/v2", "https://api.example:8443/v2")
    assert not KEY_HEADERS & set(transport.seen[1])


class Failing(urllib.request.OpenerDirector):
    def __init__(self, error: BaseException) -> None:
        super().__init__()
        self.failure = error

    def open(self, *args: Any, **kwargs: Any) -> Any:
        raise self.failure


@pytest.mark.parametrize(
    "error",
    [
        UnicodeError("label empty or too long"),  # an over-long or odd host name
        ValueError("Invalid IPv6 URL"),
        http.client.InvalidURL("URL can't contain control characters"),
        http.client.IncompleteRead(b"par", 10),  # the server cut the body short
    ],
)
def test_fetch_reports_a_bad_url_or_a_cut_connection_instead_of_raising(
    error: BaseException,
) -> None:
    resp = fetch("https://example.org/ads.txt", opener=Failing(error))
    assert resp.status is None and resp.body == b"" and resp.error
    assert type(error).__name__ in resp.error
