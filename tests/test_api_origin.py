"""Other web pages must not start or stop captures or change settings (review P2-17).

The token cookie is sent to every port on 127.0.0.1, so the token alone does not tell a request
from the UI apart from one a page on another local port made. The browser's own headers do.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from starlette.testclient import TestClient

from winad.api.app import create_app
from winad.storage.db import Store

TOKEN = "test-token"
H = {"X-WinAd-Token": TOKEN}
LOCAL = ("127.0.0.1", 50000)


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    path = tmp_path / "winad.db"
    store = Store(path)
    store.end_session(store.begin_session("medal", "origin test"), "test")
    store.close()
    return TestClient(create_app(path, TOKEN), client=LOCAL)


# The state-changing routes, as (method, path, body). All are valid requests when sent from the UI.
MUTATING = [
    ("POST", "/api/admin/reload", None),
    ("POST", "/api/capture/stop", None),
    ("PUT", "/api/admin/ignore-hosts", b'{"local": []}'),
    ("DELETE", "/api/admin/secrets/NOPE_KEY", None),
]


def _send(client: TestClient, method: str, path: str, body: bytes | None, **headers: str):
    merged = {**H, **headers}
    if body is not None:
        merged.setdefault("Content-Type", "application/json")
    return client.request(method, path, headers=merged, content=body)


@pytest.mark.parametrize(("method", "path", "body"), MUTATING)
@pytest.mark.parametrize("site", ["cross-site", "same-site"])
def test_cross_site_writes_are_refused(
    client: TestClient, method: str, path: str, body: bytes | None, site: str
) -> None:
    """`same-site` matters: another port on localhost counts as the same site."""
    r = _send(client, method, path, body, **{"Sec-Fetch-Site": site})
    assert r.status_code == 403, r.text
    assert r.json()["error"] == "cross_site"


@pytest.mark.parametrize(("method", "path", "body"), MUTATING)
@pytest.mark.parametrize("site", ["same-origin", "none", None])
def test_same_origin_and_non_browser_writes_get_through(
    client: TestClient, method: str, path: str, body: bytes | None, site: str | None
) -> None:
    """No Sec-Fetch-Site at all means curl or a script, not a browser page."""
    extra = {"Sec-Fetch-Site": site} if site else {}
    r = _send(client, method, path, body, **extra)
    assert r.status_code != 403, r.text


def test_cross_site_reads_are_not_blocked(client: TestClient) -> None:
    """Reads stay open to the token holder: the guard is for writes."""
    r = client.get("/api/sessions", headers={**H, "Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 200


def test_the_token_is_still_checked_first(client: TestClient) -> None:
    r = client.post("/api/admin/reload", headers={"Sec-Fetch-Site": "same-origin"})
    assert r.status_code == 401


# -- older browsers and --listen: no Sec-Fetch-Site, so compare Origin with Host --------------


def test_a_foreign_origin_is_refused_when_the_browser_sends_no_fetch_metadata(
    client: TestClient,
) -> None:
    r = client.post("/api/admin/reload", headers={**H, "Origin": "http://localhost:3000"})
    assert r.status_code == 403


def test_a_null_origin_is_refused(client: TestClient) -> None:
    r = client.post("/api/admin/reload", headers={**H, "Origin": "null"})
    assert r.status_code == 403


def test_the_servers_own_origin_is_allowed_without_fetch_metadata(client: TestClient) -> None:
    """`winad ui --listen` from another machine over http: the browser sends Origin but no
    Sec-Fetch-Site (the page is not a secure context), and Origin equals Host."""
    r = client.post(
        "/api/admin/reload",
        headers={**H, "Host": "192.168.1.20:8765", "Origin": "http://192.168.1.20:8765"},
    )
    assert r.status_code == 200, r.text


def test_the_fetch_header_wins_over_origin(client: TestClient) -> None:
    """Behind the Vite dev proxy Origin and Host agree, and the browser says same-origin."""
    r = client.post(
        "/api/admin/reload",
        headers={**H, "Sec-Fetch-Site": "same-origin", "Origin": "http://testserver"},
    )
    assert r.status_code == 200, r.text


# -- json_body needs a JSON content type ------------------------------------------------------


@pytest.mark.parametrize("content_type", ["text/plain", "application/x-www-form-urlencoded", None])
def test_a_body_that_is_not_declared_json_is_refused(
    client: TestClient, content_type: str | None
) -> None:
    """text/plain is the one a cross-origin form or no-cors fetch can send without a preflight."""
    headers = dict(H)
    if content_type:
        headers["Content-Type"] = content_type
    r = client.put("/api/admin/ignore-hosts", headers=headers, content=b'{"local": []}')
    assert r.status_code == 415, r.text
    assert r.json()["error"] == "unsupported_media_type"


@pytest.mark.parametrize(
    "content_type", ["application/json", "application/json; charset=utf-8", "Application/JSON"]
)
def test_a_json_body_is_accepted(client: TestClient, content_type: str) -> None:
    r = client.put(
        "/api/admin/ignore-hosts",
        headers={**H, "Content-Type": content_type},
        content=b'{"local": []}',
    )
    assert r.status_code == 200, r.text


def test_an_empty_body_needs_no_content_type(client: TestClient) -> None:
    """The UI posts capture/stop and admin/reload with no body and no Content-Type."""
    r = client.post("/api/capture/stop", headers=H)
    assert r.status_code != 415
    r = client.post("/api/admin/reload", headers={**H, "Content-Type": "text/plain"})
    assert r.status_code == 200
