"""GET /api/sessions/{id}/findings: the Brief screen's data (U1)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from starlette.testclient import TestClient
from test_findings import build_session

from winad.analysis.run import analyse_session
from winad.api.app import create_app
from winad.capture.offline import replay_recording
from winad.storage.db import Store

STARTUP = Path(__file__).parent / "fixtures" / "medal-startup-45s.redacted.jsonl.gz"
TOKEN = "test-token"
H = {"X-WinAd-Token": TOKEN}
KPIS = (
    "auctions", "bid_rate", "win_rate", "timeout_rate", "rendered", "viewable", "observed_ecpm",
    "observed_value_per_hour",
)  # fmt: skip


@pytest.fixture(scope="module")
def dist(tmp_path_factory: pytest.TempPathFactory) -> Path:
    d = tmp_path_factory.mktemp("dist")
    (d / "index.html").write_text("<!doctype html><title>WinAd</title>", encoding="utf-8")
    return d


@pytest.fixture(scope="module")
def fixture_client(tmp_path_factory: pytest.TempPathFactory, dist: Path) -> tuple[TestClient, int]:
    if not STARTUP.exists():
        pytest.skip("fixture not generated")
    db = tmp_path_factory.mktemp("apif") / "winad.db"
    sid, _, _ = asyncio.run(replay_recording(STARTUP, db, label="startup"))
    store = Store(db)
    analyse_session(store, sid)
    store.close()
    return TestClient(create_app(db, TOKEN, ui_dist=dist)), sid


@pytest.fixture(scope="module")
def synthetic_client(
    tmp_path_factory: pytest.TempPathFactory, dist: Path
) -> tuple[TestClient, int, int]:
    db = tmp_path_factory.mktemp("apis") / "winad.db"
    store = Store(db)
    base = build_session(store, label="base", lean=True)
    sid = build_session(store, label="new")
    store.close()
    return TestClient(create_app(db, TOKEN, ui_dist=dist)), base, sid


def test_shape_on_the_redacted_fixture(fixture_client: tuple[TestClient, int]) -> None:
    client, sid = fixture_client
    r = client.get(f"/api/sessions/{sid}/findings", headers=H)
    assert r.status_code == 200
    b = r.json()
    assert set(b) >= {
        "session_id", "verdict", "counts", "findings", "kpis", "baseline", "top_bidders",
        "top_advertisers", "changes", "health",
    }  # fmt: skip
    assert b["session_id"] == sid and b["baseline"] is None  # the only session
    assert set(b["counts"]) == {"critical", "warn", "info", "insight"}
    assert set(b["kpis"]) == set(KPIS)
    assert {"headline", "tone", "detail", "trust"} <= set(b["verdict"])
    for f in b["findings"]:
        assert {"id", "rule", "severity", "subject", "title", "detail", "evidence", "impact",
                "confidence", "next_action", "flags"} <= set(f)  # fmt: skip
        assert f["severity"] in b["counts"]
        assert f["confidence"] in ("hook", "network", "inferred")
        assert f["evidence"]["query_errors"] == []
    # "latest" works like the summary endpoint
    assert client.get("/api/sessions/latest/findings", headers=H).json()["session_id"] == sid


def test_evidence_query_matches_the_requests_endpoint(
    fixture_client: tuple[TestClient, int],
) -> None:
    client, sid = fixture_client
    b = client.get(f"/api/sessions/{sid}/findings", headers=H).json()
    checked = 0
    for f in b["findings"]:
        e = f["evidence"]
        if not e["query"]:
            continue
        listed = client.get(f"/api/sessions/{sid}/requests", headers=H,
                            params={"q": e["query"], "limit": 1}).json()  # fmt: skip
        assert listed["query"]["errors"] == []
        assert listed["total"] == e["rows"], (f["rule"], e["query"])
        checked += 1
    assert checked >= 3


def test_kpis_agree_with_the_summary(synthetic_client: tuple[TestClient, int, int]) -> None:
    client, base, sid = synthetic_client
    b = client.get(f"/api/sessions/{sid}/findings", headers=H).json()
    s = client.get(f"/api/sessions/{sid}/summary", headers=H).json()
    k = b["kpis"]
    assert k["auctions"]["value"] == s["auctions_hook"] == 2  # the KPI stays hook-based
    [usd] = s["observed_value"]["values"]
    assert k["observed_ecpm"]["value"] == usd["ecpm"]
    assert k["observed_value_per_hour"]["value"] == usd["per_hour"]
    assert b["top_bidders"]["rendered_wins"] == s["observed_value"]["rendered_wins"]
    # never called revenue except to say what it is not
    for kpi in k.values():
        assert "revenue" not in kpi["label"].lower()


def test_baseline_default_override_and_errors(
    synthetic_client: tuple[TestClient, int, int],
) -> None:
    client, base, sid = synthetic_client
    b = client.get(f"/api/sessions/{sid}/findings", headers=H).json()
    assert b["baseline"]["session_id"] == base and b["baseline"]["label"] == "base"
    assert b["kpis"]["auctions"]["delta"] == 1 and b["kpis"]["auctions"]["baseline"] == 1
    assert any(c["kind"] == "bidder" and "OpenX" in c["added"] for c in b["changes"])
    explicit = client.get(f"/api/sessions/{sid}/findings?baseline={base}", headers=H).json()
    assert explicit["baseline"]["auto"] is False
    off = client.get(f"/api/sessions/{sid}/findings?baseline=none", headers=H).json()
    assert off["baseline"] is None and off["changes"] == []
    assert off["kpis"]["auctions"]["delta"] is None
    assert client.get(f"/api/sessions/{sid}/findings?baseline=99", headers=H).status_code == 404
    assert client.get(f"/api/sessions/{sid}/findings?baseline=x", headers=H).status_code == 400
    assert client.get("/api/sessions/999/findings", headers=H).status_code == 404
    assert client.get(f"/api/sessions/{sid}/findings").status_code == 401


def test_results_are_cached_until_the_session_changes(tmp_path: Path, dist: Path) -> None:
    import sqlite3

    db = tmp_path / "winad.db"
    store = Store(db)
    sid = build_session(store, label="one", lean=True)
    store.close()
    app = create_app(db, TOKEN, ui_dist=dist)
    client = TestClient(app)
    first = client.get(f"/api/sessions/{sid}/findings", headers=H).json()
    assert client.get(f"/api/sessions/{sid}/findings", headers=H).json() == first
    assert len(app.state.findings_cache) == 1
    client.get(f"/api/sessions/{sid}/findings?baseline=none", headers=H)
    assert len(app.state.findings_cache) == 2
    # a new hook event (a live session growing) means a fresh analysis
    raw = sqlite3.connect(db)
    run = raw.execute("SELECT id FROM runs WHERE session_id = ?", (sid,)).fetchone()[0]
    raw.execute(
        "INSERT INTO ad_events (run_id, library, type, auction_id, wall_time)"
        " VALUES (?, 'prebid', 'auctionInit', 'B2', 5.0)",
        (run,),
    )
    raw.commit()
    raw.close()
    again = client.get(f"/api/sessions/{sid}/findings", headers=H).json()
    assert again["kpis"]["auctions"]["value"] == first["kpis"]["auctions"]["value"] + 1


def test_findings_ranked_with_hook_rules(synthetic_client: tuple[TestClient, int, int]) -> None:
    client, base, sid = synthetic_client
    b = client.get(f"/api/sessions/{sid}/findings", headers=H).json()
    order = ["critical", "warn", "info", "insight"]
    ranks = [order.index(f["severity"]) for f in b["findings"]]
    assert ranks == sorted(ranks)
    rules = {f["rule"] for f in b["findings"]}
    assert {"bid.late", "bidder.timeouts", "ids.provider_failing", "render.failed"} <= rules
    assert b["counts"]["insight"] >= 2
    assert b["verdict"]["trust"]["level"] == "partly trusted"
