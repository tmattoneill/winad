import base64
import json

import pytest

from winad.cdp.redact import TOKEN_RE, Redactor, check_lines, looks_like_id

KEY = b"0123456789abcdef"


@pytest.fixture
def r() -> Redactor:
    return Redactor(key=KEY)


def is_token(value: str) -> bool:
    return bool(TOKEN_RE.fullmatch(value))


def test_tokens_are_stable_and_keyed(r: Redactor) -> None:
    assert r.token("abc123") == r.token("abc123")
    assert r.token("abc123") != r.token("abc124")
    assert Redactor(key=b"another key 1234").token("abc123") != r.token("abc123")
    assert r.token(r.token("abc123")) == r.token("abc123")  # idempotent


def test_url_keeps_structure_and_tokenises_values(r: Redactor) -> None:
    out = r.url(
        "https://ib.adnxs.com/setuid?entity=483&code=047A87FA85016A950CC79FE584CF6BC5&gdpr=1"
    )
    assert out.startswith("https://ib.adnxs.com/setuid?entity=483&code=rdx")
    assert out.endswith("&gdpr=1")


def test_sensitive_query_keys_always_tokenised(r: Redactor) -> None:
    out = r.url("https://medal.tv/ads/x?uid=42&ap=home-billboard&c=25")
    assert "uid=rdx" in out
    assert "ap=rdx" in out  # longer than 12: tokenised out of caution
    assert "c=25" in out


def test_bare_query_values_are_redacted(r: Redactor) -> None:
    inner = "https%3A%2F%2Fads.example%2Fsync%3Fuid%3D161366868480123937"
    out = r.url(f"https://ib.adnxs.com/getuid?{inner}")
    assert "161366868480123937" not in out


def test_ids_in_path_segments_tokenised(r: Redactor) -> None:
    out = r.url("https://cm.example.com/5f771db5775920b3ea597ee1392355e9.gif?x=1")
    assert out.startswith("https://cm.example.com/rdx") and out.endswith(".gif?x=1")
    assert r.url("https://x.example/t/v2/sync/161366868480123937").endswith(
        "/sync/" + r.token("161366868480123937")
    )


def test_path_params_and_encoded_urls(r: Redactor) -> None:
    out = r.url("https://dpm.demdex.net/ibs:dpid=358&dpuuid=AbC123def456GhI789jkl")
    assert "dpid=358" in out and "dpuuid=rdx" in out
    out = r.url("https://ad.example/ddm/activity/dc_oe=x;dc_rmcid=12345678901234567;eps=1")
    assert "12345678901234567" not in out and ";eps=1" in out
    nested = "https%3A%2F%2Fib.adnxs.com%2Fsetuid%3Fuid%3DAbC123def456GhI789jklmn"
    out = r.url(f"https://x.bidswitch.net/check_uuid/{nested}")
    assert "AbC123def456GhI789jklmn" not in out and "ib.adnxs.com" in out


def test_ip_in_path_mapped_to_test_net(r: Redactor) -> None:
    out = r.url("https://rr3.c.2mdn.net/videoplayback/mip/80.249.28.178/mm/42")
    assert "80.249.28.178" not in out and "/mip/203.0.113." in out


def test_relative_location_header_query_redacted(r: Redactor) -> None:
    out = r.header("location", "/setuid?ip=80.249.28.178&gdpr=1")
    assert out.startswith("/setuid?ip=rdx") and out.endswith("&gdpr=1")


def test_id_used_as_query_key(r: Redactor) -> None:
    out = r.url("https://cdn.indexww.com/ht/htw-pixel.gif?AbCdEf123456789GhIjK%261844=&gdpr=1")
    assert "AbCdEf123456789GhIjK" not in out and out.endswith("&gdpr=1")


def test_headers_allowlist(r: Redactor) -> None:
    out = r.headers(
        {
            "Content-Type": "application/json",
            "Cookie": "uuid2=161366868480123937; ab=1",
            "set-cookie": "id=XyZ123abc456def789; Path=/; Secure",
            "X-Request-Id": "f81d4fae7dec11d0a76500a0c91e6bf6",
            "Referer": "https://medal.tv/ads/x?ppid=abcdef0123456789abcdef",
            "x-frame-options": "DENY",
        }
    )
    assert out["Content-Type"] == "application/json"
    assert out["Cookie"].startswith("uuid2=rdx") and "; ab=rdx" in out["Cookie"]
    assert out["set-cookie"].startswith("id=rdx") and out["set-cookie"].endswith("; Path=/; Secure")
    assert is_token(out["X-Request-Id"])
    assert "ppid=rdx" in out["Referer"]
    assert out["x-frame-options"] == "DENY"


def test_learned_values_scrubbed_everywhere(r: Redactor) -> None:
    at = base64.b64encode(
        json.dumps({"gameInterests": ["dune-awakening"], "ageRange": "55-59"}).encode()
    ).decode()
    page = f"https://medal.tv/ads/b?uid=400480592&ppid=fa91fdc214719bd4&ipv4=80.249.28.178&at={at}"
    r.learn_from([{"method": "Target.targetInfoChanged", "params": {"targetInfo": {"url": page}}}])
    text = r.text("user 400480592 likes dune-awakening, age 55-59, from 80.249.28.178")
    for value in ("400480592", "dune-awakening", "55-59", "80.249.28.178"):
        assert value not in text
    assert r.harmless("55-59") is False


def test_cdp_ids_kept_intact(r: Redactor) -> None:
    msg = {
        "method": "Page.frameNavigated",
        "params": {"frame": {"id": "8C2D1F5B0E6A4C3B9D7E1F2A3B4C5D6E", "loaderId": "ABC"}},
    }
    assert r.message(msg) == msg
    ctx = {
        "method": "Runtime.consoleAPICalled",
        "params": {"executionContextUniqueId": "-1234567890123456789.-987654321098765432"},
    }
    assert r.message(ctx) == ctx


def test_not_ids(r: Redactor) -> None:
    assert not looks_like_id("instrumentation_2025_08_20")
    assert not looks_like_id("b1sync.zemanta.com")
    assert not looks_like_id("1795869514418")  # epoch ms
    assert looks_like_id("161366868480123937")
    assert looks_like_id("AbC123def456GhI789")


def test_json_body_keeps_structure(r: Redactor) -> None:
    body = json.dumps(
        {
            "imp": [{"id": "1", "tagid": "MedalTV_Outstream_Desktop", "bidfloor": 0.5}],
            "user": {
                "buyeruid": "abc",
                "ext": {"eids": [{"source": "id5-sync.com", "uids": [{"id": "ID5*xyz123abc456"}]}]},
            },
            "device": {"ip": "80.249.28.178", "w": 1920},
            "site": {"page": "https://medal.tv/ads/x?uid=1"},
            "uid": 400480592,
        }
    )
    out = json.loads(r.body(body))
    assert out["imp"][0]["tagid"] == "MedalTV_Outstream_Desktop"
    assert out["imp"][0]["bidfloor"] == 0.5
    assert is_token(out["user"]["buyeruid"])
    assert out["user"]["ext"]["eids"][0]["source"] == "id5-sync.com"
    assert is_token(out["user"]["ext"]["eids"][0]["uids"][0]["id"])
    assert is_token(out["device"]["ip"]) and out["device"]["w"] == 1920
    assert "uid=rdx" in out["site"]["page"]
    assert out["uid"] != 400480592


def test_message_walk(r: Redactor) -> None:
    msg = {
        "method": "Network.requestWillBeSentExtraInfo",
        "sessionId": "S1",
        "params": {
            "requestId": "1234.56",
            "associatedCookies": [
                {
                    "cookie": {
                        "name": "uuid2",
                        "value": "161366868480123937",
                        "domain": ".adnxs.com",
                        "path": "/",
                    }
                }
            ],
            "headers": {"cookie": "uuid2=161366868480123937"},
        },
    }
    out = r.message(msg)
    assert out["sessionId"] == "S1" and out["params"]["requestId"] == "1234.56"
    cookie = out["params"]["associatedCookies"][0]["cookie"]
    assert (
        cookie["name"] == "uuid2" and is_token(cookie["value"]) and cookie["domain"] == ".adnxs.com"
    )
    ws = r.message(
        {
            "method": "Network.webSocketFrameReceived",
            "params": {"response": {"payloadData": "hi bob"}},
        }
    )
    assert ws["params"]["response"]["payloadData"] == "<6 chars redacted>"


def test_user_paths(r: Redactor) -> None:
    out = r.url("file:///C:/Users/thomasoneill/AppData/Local/Medal/current/resources/app.asar/x.js")
    assert "/Users/user/AppData" in out
    assert "thomasoneill" not in r.text(r"C:\Users\thomasoneill\AppData")


def test_check_finds_leaks_and_passes_clean_output(r: Redactor) -> None:
    secret = "161366868480123937"
    r.token(secret, "id")
    leaked = [
        json.dumps(
            {"t": 1, "dir": "in", "msg": {"method": "X", "params": {"url": f"https://a/{secret}"}}}
        )
    ]
    kinds = {f.kind for f in check_lines(leaked, r)}
    assert "LEAK: redacted value still present" in kinds
    clean = [
        json.dumps(
            {
                "t": 1,
                "dir": "in",
                "msg": {"method": "X", "params": {"url": r.url(f"https://a/{secret}")}},
            }
        )
    ]
    assert [f for f in check_lines(clean, r) if not f.kind.startswith("high-entropy")] == []
    ip = [
        json.dumps(
            {
                "t": 1,
                "dir": "in",
                "msg": {"params": {"x": "from 80.249.28.178", "server": "nginx/1.27.1.1"}},
            }
        )
    ]
    assert [f.kind for f in check_lines(ip)] == ["public IP"]


def test_emails_tokenised_and_long_runs_stay_fast(r: Redactor) -> None:
    import time

    out = r.text("contact bob.smith+ads@example.co.uk today")
    assert "bob.smith" not in out and "rdx" in out
    start = time.perf_counter()
    r.text("A1b2C3d4" * 20_000)  # a long base64-like run with no @
    assert time.perf_counter() - start < 1.0


def test_ad_hook_payload_is_walked_as_json() -> None:
    r = Redactor(key=b"k" * 32)
    event = {
        "lib": "prebid", "type": "bidResponse", "version": "9.19.0",
        "data": {"bidder": "ttd", "cpm": 0.42, "adId": "3f2a9c41b7e8d0aa",
                 "vastUrl": "https://pbs.example/cache?uuid=9b1e6f0a-7c2d-4e5f-8a9b-0c1d2e3f4a5b"},
    }  # fmt: skip
    msg = {
        "method": "Runtime.bindingCalled",
        "params": {"name": "__winad", "payload": json.dumps(event)},
    }
    out = json.loads(r.message(msg)["params"]["payload"])
    assert out["type"] == "bidResponse" and out["data"]["bidder"] == "ttd"
    assert out["data"]["cpm"] == 0.42
    assert "9b1e6f0a" not in out["data"]["vastUrl"]
