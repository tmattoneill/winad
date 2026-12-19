"""Admin panel API: config files behind the UI (rules overlay, secrets, enrichment)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
import yaml
from starlette.testclient import TestClient

from winad.api.app import create_app
from winad.api.routes.capture import CaptureController
from winad.capture.records import RequestRecord
from winad.core.classifier import Classifier
from winad.storage.db import Item, Store

TOKEN = "test-token"
H = {"X-WinAd-Token": TOKEN}
LOCAL = ("127.0.0.1", 50000)
KEY = "sk-test-0123456789abcdef"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("WINAD_HOME", str(h))
    monkeypatch.delenv("SINCERA_API_KEY", raising=False)
    monkeypatch.delenv("WINAD_TEST_KEY", raising=False)
    return h


def _db(path: Path, *, ended: bool = True) -> int:
    store = Store(path)
    sid = store.begin_session("medal", "admin test")
    run = store.begin_run(sid)

    def req(rid: str, url: str) -> RequestRecord:
        r = RequestRecord(request_id=rid, seq=0, hop=0, session_id="s")
        r.url, r.method, r.status, r.wall_time = url, "POST", 200, 1.0
        return r

    store.write_batch(
        [
            Item("request", run, req("1", "https://bid.zedssp.example/openrtb")),
            Item("request", run, req("2", "https://bid.zedssp.example/openrtb")),
            Item("request", run, req("3", "https://unknown-bidder.example/hb")),
        ]
    )
    with store.transaction():
        store.db.execute("UPDATE requests SET ad_context = 1")
        store.db.execute(
            "UPDATE requests SET vendor = 'Unknown Prebid bidder', category = 'ssp' "
            "WHERE url LIKE '%unknown-bidder%'"
        )
        for bidder, vendor in [("zzcode", None), ("zzcode", None), ("pubmatic", "PubMatic")]:
            store.db.execute(
                "INSERT INTO ad_events (run_id, library, type, bidder, vendor, ad_unit, wall_time)"
                " VALUES (?, 'prebid', 'bidResponse', ?, ?, 'top', 1.0)",
                (run, bidder, vendor),
            )
    if ended:
        store.end_session(sid, "test")
    store.close()
    return sid


@pytest.fixture
def db(tmp_path: Path, home: Path) -> tuple[Path, int]:
    path = tmp_path / "winad.db"
    return path, _db(path)


@pytest.fixture
def client(db: tuple[Path, int]) -> TestClient:
    return TestClient(create_app(db[0], TOKEN), client=LOCAL)


def _overlay(home: Path) -> dict:
    return yaml.safe_load((home / "rules.local.yaml").read_text(encoding="utf-8")) or {}


# -- overview, bidder codes -----------------------------------------------------------------


def test_config_overview(client: TestClient, home: Path) -> None:
    r = client.get("/api/admin/config", headers=H)
    assert r.status_code == 200
    data = r.json()
    assert data["data_dir"] == str(home)
    assert data["rules"]["mode"] == "packaged" and data["rules"]["overlay_exists"] is False
    assert data["rules"]["base"]["rules"] > 10
    assert data["local_client"] is True and data["capture_running"] is False


def test_admin_needs_the_token(client: TestClient) -> None:
    assert client.get("/api/admin/config").status_code == 401
    assert client.put("/api/admin/bidders", json={"code": "x", "vendor": "X"}).status_code == 401


def test_map_a_bidder_code_writes_the_overlay_and_reloads(client: TestClient, home: Path) -> None:
    app = client.app
    before = app.state.classifier  # type: ignore[attr-defined]
    assert before.vendor_for_code("zzcode") is None
    r = client.put("/api/admin/bidders", headers=H, json={"code": "ZZcode", "vendor": "Zed SSP"})
    assert r.status_code == 200, r.text
    assert r.json()["vendor"] == "Zed SSP" and r.json()["reload"]["restart_required"] is False
    assert _overlay(home)["bidder_codes"] == {"zzcode": "Zed SSP"}
    after = app.state.classifier  # type: ignore[attr-defined]
    assert after is not before and after.vendor_for_code("zzcode") == "Zed SSP"
    items = {i["code"]: i for i in client.get("/api/admin/bidders", headers=H).json()["items"]}
    assert items["zzcode"]["origin"] == "local"
    assert items["ttd"]["origin"] == "packaged"
    assert "Zed SSP" in client.get("/api/admin/bidders", headers=H).json()["vendors"]


def test_remove_and_revert_a_packaged_code(client: TestClient, home: Path) -> None:
    client.put("/api/admin/bidders", headers=H, json={"code": "ttd", "vendor": None})
    assert _overlay(home)["bidder_codes"] == {"ttd": None}
    items = {i["code"]: i for i in client.get("/api/admin/bidders", headers=H).json()["items"]}
    assert items["ttd"]["origin"] == "removed" and items["ttd"]["packaged_vendor"]
    client.put("/api/admin/bidders", headers=H, json={"code": "ttd", "revert": True})
    assert "bidder_codes" not in _overlay(home)
    assert (home / "rules.local.yaml.bak").is_file()


def test_bad_bidder_input_is_400(client: TestClient) -> None:
    assert client.put("/api/admin/bidders", headers=H, json={"code": ""}).status_code == 400
    assert client.put("/api/admin/bidders", headers=H, json={"code": "a b"}).status_code == 400
    assert client.put("/api/admin/bidders", headers=H, json={"code": "x"}).status_code == 400
    json_type = {**H, "Content-Type": "application/json"}
    r = client.put("/api/admin/bidders", headers=json_type, content=b"not json")
    assert r.status_code == 400 and r.json()["message"] == "Body must be JSON."


# -- rules, ignore hosts, buyers ------------------------------------------------------------


def test_rules_validate_before_writing(client: TestClient, home: Path) -> None:
    bad = {"vendor": "Zed SSP", "category": "ssp", "match": {"path_regex": "("}}
    r = client.put("/api/admin/rules", headers=H, json={"rules": [bad]})
    assert r.status_code == 400 and "path_regex" in r.json()["message"]
    assert not (home / "rules.local.yaml").exists()
    r = client.put("/api/admin/rules", headers=H, json={"rules": [{"vendor": "X"}]})
    assert r.status_code == 400 and "Not saved" in r.json()["message"]


def test_rules_dry_run_previews_without_writing(client: TestClient, home: Path) -> None:
    rule = {"vendor": "Zed SSP", "category": "ssp", "match": {"host_suffix": "zedssp.example"}}
    r = client.put(
        "/api/admin/rules",
        headers=H,
        json={"rules": [rule], "dry_run": True, "test_urls": ["https://bid.zedssp.example/x"]},
    )
    assert r.status_code == 200, r.text
    assert r.json()["tests"] == [
        {"url": "https://bid.zedssp.example/x", "vendor": "Zed SSP", "category": "ssp"}
    ]
    assert not (home / "rules.local.yaml").exists()
    r = client.put("/api/admin/rules", headers=H, json={"rules": [rule], "disable": ["PubMatic"]})
    assert r.status_code == 200
    data = client.get("/api/admin/rules", headers=H).json()
    assert data["local"][0]["vendor"] == "Zed SSP" and data["disable"] == ["PubMatic"]
    assert any(p["disabled"] for p in data["packaged"] if p["vendor"] == "PubMatic")
    classifier = client.app.state.classifier  # type: ignore[attr-defined]
    assert classifier.classify("https://hbopenbid.pubmatic.com/translator") is None


def test_ignore_hosts_and_buyers(client: TestClient, home: Path) -> None:
    r = client.put("/api/admin/ignore-hosts", headers=H, json={"local": ["Example.org"]})
    assert r.status_code == 200
    data = client.get("/api/admin/ignore-hosts", headers=H).json()
    assert data["local"] == ["example.org"] and "medal.tv" in data["packaged"]
    assert client.app.state.classifier.is_ignored("a.example.org")  # type: ignore[attr-defined]
    assert client.put("/api/admin/ignore-hosts", headers=H, json={"local": 5}).status_code == 400
    r = client.put(
        "/api/admin/buyers", headers=H, json={"local": [{"buyer": "Zed DSP", "hosts": ["zed.dsp"]}]}
    )
    assert r.status_code == 200
    eff = client.get("/api/admin/buyers", headers=H).json()["effective"]
    assert {"buyer": "Zed DSP", "hosts": ["zed.dsp"]} in eff
    assert client.put("/api/admin/buyers", headers=H, json={"local": [{}]}).status_code == 400


@pytest.mark.parametrize("path", ["ignore-hosts", "buyers"])
@pytest.mark.parametrize(
    "body", [{}, {"local": None}, {"local": "example.org"}, {"local": {"a": 1}}]
)
def test_a_missing_or_non_list_local_is_refused_and_keeps_the_entries(
    client: TestClient, home: Path, path: str, body: dict
) -> None:
    entry = {"ignore-hosts": "keep.example", "buyers": {"buyer": "Keep DSP", "hosts": ["keep.dsp"]}}
    saved = client.put(f"/api/admin/{path}", headers=H, json={"local": [entry[path]]})
    assert saved.status_code == 200
    before = (home / "rules.local.yaml").read_text(encoding="utf-8")
    r = client.put(f"/api/admin/{path}", headers=H, json=body)
    assert r.status_code == 400 and "local" in r.json()["message"]
    assert (home / "rules.local.yaml").read_text(encoding="utf-8") == before
    assert client.get(f"/api/admin/{path}", headers=H).json()["local"] == [entry[path]]
    # An explicit empty list still clears the entries, on purpose.
    assert client.put(f"/api/admin/{path}", headers=H, json={"local": []}).status_code == 200
    assert client.get(f"/api/admin/{path}", headers=H).json()["local"] == []


def test_broken_overlay_file_is_reported_not_overwritten(client: TestClient, home: Path) -> None:
    (home / "rules.local.yaml").write_text("bidder_codes: [oops\n", encoding="utf-8")
    r = client.put("/api/admin/bidders", headers=H, json={"code": "a", "vendor": "A"})
    assert r.status_code == 409
    assert (home / "rules.local.yaml").read_text(encoding="utf-8") == "bidder_codes: [oops\n"
    assert client.get("/api/admin/config", headers=H).json()["rules"]["overlay_error"]


# -- reload, re-analyse ---------------------------------------------------------------------


def test_reload_swaps_the_classifier_and_flags_a_running_capture(
    db: tuple[Path, int], home: Path
) -> None:
    ctl = CaptureController(db[0], Classifier.load_default())
    c = TestClient(create_app(db[0], TOKEN, live=ctl), client=LOCAL)
    (home / "rules.local.yaml").write_text("bidder_codes: {zzcode: Zed SSP}\n", encoding="utf-8")
    r = c.post("/api/admin/reload", headers=H)
    assert r.status_code == 200 and r.json()["restart_required"] is False
    assert c.app.state.classifier.vendor_for_code("zzcode") == "Zed SSP"  # type: ignore[attr-defined]
    assert ctl.classifier is c.app.state.classifier  # type: ignore[attr-defined]
    ctl.state = "running"
    assert c.post("/api/admin/reload", headers=H).json()["restart_required"] is True
    r = c.post("/api/admin/reanalyse", headers=H)
    assert r.status_code == 409 and r.json()["error"] == "capture_running"


def test_reanalyse_re_resolves_ad_event_vendors(client: TestClient, db: tuple[Path, int]) -> None:
    path, sid = db
    client.put("/api/admin/bidders", headers=H, json={"code": "zzcode", "vendor": "Zed SSP"})
    r = client.post(f"/api/admin/reanalyse?session={sid}", headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["counts"]["ad_event_vendors"] == 2
    con = sqlite3.connect(path)
    vendors = [v for (v,) in con.execute("SELECT vendor FROM ad_events ORDER BY id")]
    con.close()
    assert vendors == ["Zed SSP", "Zed SSP", "PubMatic"]


def test_reanalyse_refuses_a_session_that_has_not_ended(tmp_path: Path, home: Path) -> None:
    path = tmp_path / "live.db"
    sid = _db(path, ended=False)
    c = TestClient(create_app(path, TOKEN), client=LOCAL)
    r = c.post(f"/api/admin/reanalyse?session={sid}", headers=H)
    assert r.status_code == 409 and r.json()["error"] == "session_live"


def test_unmapped_codes_and_hosts(client: TestClient, db: tuple[Path, int]) -> None:
    data = client.get(f"/api/admin/unmapped?session={db[1]}", headers=H).json()
    assert [(c["code"], c["events"]) for c in data["codes"]] == [("zzcode", 2)]
    assert data["unknown_bidder_hosts"][0]["host"] == "unknown-bidder.example"
    hosts = {h["host"]: h for h in data["unclassified_post_hosts"]}
    assert hosts["bid.zedssp.example"]["requests"] == 2
    assert hosts["bid.zedssp.example"]["now_vendor"] is None
    client.put("/api/admin/bidders", headers=H, json={"code": "zzcode", "vendor": "Zed SSP"})
    data = client.get("/api/admin/unmapped", headers=H).json()
    assert data["codes"] == [] and data["stale_events"] == 2  # mapped now; re-analyse applies it


# -- secrets --------------------------------------------------------------------------------


def test_secrets_are_masked_and_set_locally(client: TestClient, home: Path) -> None:
    r = client.put("/api/admin/secrets", headers=H, json={"name": "SINCERA_API_KEY", "value": KEY})
    assert r.status_code == 200
    assert r.json()["item"]["last4"] == "cdef"
    listing = client.get("/api/admin/secrets", headers=H)
    assert KEY not in listing.text
    item = next(i for i in listing.json()["items"] if i["name"] == "SINCERA_API_KEY")
    assert item["set"] and item["source"] == "file"
    assert KEY in (home / "secrets.env").read_text(encoding="utf-8")
    assert client.delete("/api/admin/secrets/SINCERA_API_KEY", headers=H).json()["removed"]
    assert (
        client.put(
            "/api/admin/secrets", headers=H, json={"name": "bad name", "value": "x"}
        ).status_code
        == 400
    )


def test_secret_writes_are_refused_from_another_machine(db: tuple[Path, int], home: Path) -> None:
    remote = TestClient(create_app(db[0], TOKEN), client=("10.0.0.5", 1234))
    r = remote.put("/api/admin/secrets", headers=H, json={"name": "WINAD_TEST_KEY", "value": KEY})
    assert r.status_code == 403 and r.json()["error"] == "forbidden"
    assert remote.delete("/api/admin/secrets/WINAD_TEST_KEY", headers=H).status_code == 403
    assert not (home / "secrets.env").exists()
    assert remote.get("/api/admin/secrets", headers=H).json()["local_client"] is False


# -- enrichment -----------------------------------------------------------------------------


def test_enrichment_sources_and_mappings(client: TestClient, home: Path) -> None:
    data = client.get("/api/admin/enrichment", headers=H).json()
    assert data["exists"] is False and "file" in data["types"]
    assert [s["name"] for s in data["sources"]] == ["ads_txt"]  # always on
    r = client.put(
        "/api/admin/enrichment/sources",
        headers=H,
        json={
            "name": "wrapper",
            "settings": {"type": "file", "path": "w.csv", "key_env": "WINAD_TEST_KEY"},
        },
    )
    assert r.status_code == 200, r.text
    cfg = yaml.safe_load((home / "enrichment.yaml").read_text(encoding="utf-8"))
    assert cfg["sources"]["wrapper"]["type"] == "file"
    src = next(s for s in client.get("/api/admin/enrichment", headers=H).json()["sources"]
               if s["name"] == "wrapper")  # fmt: skip
    assert src["key_set"] is False and src["mapping_exists"] is False

    r = client.put(
        "/api/admin/mappings/wrapper",
        headers=H,
        json={"section": "bidder.map", "key": "zz", "value": "Zed SSP"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["mapping"]["bidder"]["map"] == {"zz": "Zed SSP"}
    client.put(
        "/api/admin/mappings/wrapper", headers=H,
        json={"section": "bidder.ignore", "key": "other", "value": True},
    )  # fmt: skip
    m = client.get("/api/admin/mappings/wrapper", headers=H).json()
    assert m["exists"] and m["mapping"]["bidder"]["ignore"] == ["other"]
    assert (home / "mappings" / "wrapper.yaml").is_file()
    cov = client.get("/api/admin/mappings/wrapper/coverage", headers=H).json()
    assert cov["available"] is False and "snapshot" in cov["message"]


def test_enrichment_refuses_keys_in_yaml_and_bad_input(client: TestClient, home: Path) -> None:
    r = client.put(
        "/api/admin/enrichment/sources",
        headers=H,
        json={"name": "s", "settings": {"type": "file", "api_key": KEY}},
    )
    assert r.status_code == 400 and "Keys never go in enrichment.yaml" in r.json()["message"]
    assert not (home / "enrichment.yaml").exists()
    bad = [
        {"name": "a b", "settings": {"type": "file"}},
        {"name": "s", "settings": {"path": "x"}},
        {"name": "s", "settings": {"type": "file", "key_env": "lower"}},
    ]
    for body in bad:
        assert client.put("/api/admin/enrichment/sources", headers=H, json=body).status_code == 400
    assert client.get("/api/admin/mappings/nope", headers=H).status_code == 404
    assert client.get("/api/admin/mappings/ads_txt", headers=H).status_code == 400


def _put_source(client: TestClient, name: str, settings: dict | None):
    body = {"name": name, "settings": settings}
    return client.put("/api/admin/enrichment/sources", headers=H, json=body)


def _post_source(client: TestClient, name: str, settings: dict):
    body = {"name": name, "settings": settings}
    return client.post("/api/admin/enrichment/sources", headers=H, json=body)


def _source(client: TestClient, name: str) -> dict:
    sources = client.get("/api/admin/enrichment", headers=H).json()["sources"]
    return next(s for s in sources if s["name"] == name)


def _saved_sources(home: Path) -> dict:
    return yaml.safe_load((home / "enrichment.yaml").read_text(encoding="utf-8"))["sources"]


def test_adding_a_source_with_an_existing_name_is_a_conflict(
    client: TestClient, home: Path
) -> None:
    assert _post_source(client, "wrapper", {"type": "file", "path": "a.csv"}).status_code == 200
    before = (home / "enrichment.yaml").read_text(encoding="utf-8")
    r = _post_source(client, "wrapper", {"type": "file", "path": "other.csv"})
    assert r.status_code == 409 and "wrapper" in r.json()["message"]
    assert (home / "enrichment.yaml").read_text(encoding="utf-8") == before
    # Editing stays a separate path: PUT replaces the named source on purpose.
    assert _put_source(client, "wrapper", {"type": "file", "path": "other.csv"}).status_code == 200
    assert _source(client, "wrapper")["options"]["path"] == "other.csv"
    assert _post_source(client, "second", {"type": "file"}).status_code == 200


def test_source_options_keep_their_types(client: TestClient, home: Path) -> None:
    settings = {
        "type": "ads_txt",
        "enabled": False,
        "ttl_hours": 12,
        "domains": ["a.example", "b.example"],
        "app_domains": ["c.example"],
    }
    assert _put_source(client, "ads_txt", settings).status_code == 200
    assert _saved_sources(home)["ads_txt"] == settings
    shown = _source(client, "ads_txt")
    assert shown["enabled"] is False  # a disabled source stays listed, so it can be switched on
    assert shown["options"]["domains"] == ["a.example", "b.example"]


def test_source_options_from_the_old_form_are_coerced(client: TestClient, home: Path) -> None:
    old_form = {
        "type": "ads_txt", "enabled": "false", "ttl_hours": "12", "domains": "a.example, b.example",
    }  # fmt: skip
    assert _put_source(client, "ads_txt", old_form).status_code == 200
    assert _saved_sources(home)["ads_txt"] == {
        "type": "ads_txt", "enabled": False, "ttl_hours": 12, "domains": ["a.example", "b.example"],
    }  # fmt: skip


@pytest.mark.parametrize(
    ("option", "value"),
    [
        ("enabled", "maybe"),
        ("enabled", 3),
        ("enabled", ["x"]),
        ("ttl_hours", "soon"),
        ("ttl_hours", True),
        ("ttl_hours", -1),
        ("ttl_hours", ["1"]),
        ("domains", 5),
        ("domains", [1, 2]),
        ("domains", [{"a": 1}]),
        ("app_domains", True),
        ("path", ["w.csv"]),
        ("window", {"days": 7}),
    ],
)
def test_wrongly_typed_source_options_are_refused(
    client: TestClient, home: Path, option: str, value: object
) -> None:
    r = _put_source(client, "wrapper", {"type": "file", option: value})
    assert r.status_code == 400, r.text
    assert option in r.json()["message"]
    assert not (home / "enrichment.yaml").exists()


def test_old_string_options_in_the_file_show_as_typed_values(
    client: TestClient, home: Path
) -> None:
    (home / "enrichment.yaml").write_text(
        "sources:\n  ads_txt:\n    type: ads_txt\n    enabled: 'false'\n"
        "    domains: 'a.example,b.example'\n",
        encoding="utf-8",
    )
    shown = _source(client, "ads_txt")
    assert shown["enabled"] is False
    assert shown["options"]["domains"] == ["a.example", "b.example"]


# -- mapping files stay in WinAd's data folder -------------------------------------------------


def _map_one(client: TestClient):
    return client.put(
        "/api/admin/mappings/wrapper",
        headers=H,
        json={"section": "bidder.map", "key": "zz", "value": "Zed SSP"},
    )


def test_a_mapping_path_outside_the_data_folder_is_refused(
    client: TestClient, home: Path, tmp_path: Path
) -> None:
    outside = (str(tmp_path / "elsewhere" / "m.yaml"), "../outside.yaml", "mappings/../../up.yaml")
    for value in outside:
        r = _put_source(client, "wrapper", {"type": "file", "mapping": value})
        assert r.status_code == 400, value
        assert "mapping" in r.json()["message"] and "data folder" in r.json()["message"]
    assert not (home / "enrichment.yaml").exists()
    assert not (tmp_path / "outside.yaml").exists() and not (tmp_path / "up.yaml").exists()


def test_a_mapping_path_that_leaves_by_a_symlink_is_refused(
    client: TestClient, home: Path, tmp_path: Path
) -> None:
    (home / "mappings").mkdir()
    mapping = "mappings/link.yaml"
    try:
        (home / mapping).symlink_to(tmp_path / "target.yaml")
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
        # A directory junction exercises the same escape without symlink privileges.
        import _winapi

        outside = tmp_path / "outside"
        outside.mkdir()
        _winapi.CreateJunction(str(outside), str(home / "mappings" / "link"))
        mapping = "mappings/link/target.yaml"
    r = _put_source(client, "wrapper", {"type": "file", "mapping": mapping})
    assert r.status_code == 400 and "data folder" in r.json()["message"]


@pytest.mark.parametrize("where", ["mappings/custom.yaml", "own.yaml", "ABSOLUTE"])
def test_a_mapping_path_inside_the_data_folder_still_works(
    client: TestClient, home: Path, where: str
) -> None:
    value = str(home / "mappings" / "abs.yaml") if where == "ABSOLUTE" else where
    assert _put_source(client, "wrapper", {"type": "file", "mapping": value}).status_code == 200
    assert _map_one(client).status_code == 200
    written = Path(value) if where == "ABSOLUTE" else home / where
    assert yaml.safe_load(written.read_text(encoding="utf-8"))["bidder"]["map"] == {"zz": "Zed SSP"}


def test_a_hand_edited_mapping_path_outside_is_neither_read_nor_written(
    client: TestClient, home: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside.yaml"
    outside.write_text("bidder:\n  map: {a: B}\n", encoding="utf-8")
    (home / "enrichment.yaml").write_text(
        f"sources:\n  wrapper:\n    type: file\n    mapping: '{outside}'\n", encoding="utf-8"
    )
    assert client.get("/api/admin/mappings/wrapper", headers=H).status_code == 400
    assert _map_one(client).status_code == 400
    assert outside.read_text(encoding="utf-8") == "bidder:\n  map: {a: B}\n"
    assert not (tmp_path / "outside.yaml.bak").exists()
    assert _source(client, "wrapper")["mapping_exists"] is False  # no probing of other folders
