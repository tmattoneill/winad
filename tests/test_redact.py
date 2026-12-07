import base64
import json
import shutil
import subprocess
from pathlib import Path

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


# -- P1 review findings: floats, bodies, IPv6, home paths, sensitive headers ----------------


def check_text(text: str) -> list[str]:
    """The `check_lines` finding kinds for one string, as the checker sees a fixture line."""
    line = json.dumps({"t": 1, "dir": "in", "msg": {"params": {"x": text}}})
    return [f.kind for f in check_lines([line])]


def test_sensitive_float_keys_are_redacted_in_json(r: Redactor) -> None:
    body = json.dumps(
        {
            "device": {"geo": {"lat": 51.50735, "lon": -0.12776, "country": "GBR"}},
            "imp": [{"bidfloor": 0.5, "w": 300.0}],
        }
    )
    out = json.loads(r.body(body))
    geo = out["device"]["geo"]
    assert isinstance(geo["lat"], float) and isinstance(geo["lon"], float)
    assert geo["lat"] != 51.50735 and geo["lon"] != -0.12776
    assert -90 <= geo["lat"] <= 90 and -90 <= geo["lon"] <= 90
    assert geo["country"] == "GBR"
    assert out["imp"][0]["bidfloor"] == 0.5 and out["imp"][0]["w"] == 300.0
    # Stable within a fixture, so two copies of one coordinate still correlate.
    assert json.loads(r.body(body))["device"]["geo"] == geo
    assert "51.5073" not in r.body(body)


def body_reply(body: str) -> dict:
    return {"id": 7, "result": {"body": body, "base64Encoded": False}, "sessionId": "S1"}


def test_json_response_body_is_walked_by_key(r: Redactor) -> None:
    payload = {
        "user": {"uid": "u1", "sharedId": "s2", "pubcid": "p3"},
        "device": {"geo": {"lat": 51.50735, "lon": -0.12776}},
        "seatbid": [{"bid": [{"price": 0.42, "crid": "creative-1"}]}],
    }
    out = r.message(body_reply(json.dumps(payload)))
    body = json.loads(out["result"]["body"])
    for key in ("uid", "sharedId", "pubcid"):
        assert is_token(body["user"][key]), key
    assert body["device"]["geo"]["lat"] != 51.50735
    assert body["seatbid"][0]["bid"][0]["price"] == 0.42
    assert out["result"]["base64Encoded"] is False and out["id"] == 7
    assert "u1" not in out["result"]["body"] and "51.5073" not in out["result"]["body"]


def console(text: str) -> dict:
    return {
        "method": "Runtime.consoleAPICalled",
        "params": {"type": "log", "args": [{"type": "string", "value": text}]},
    }


def test_json_console_text_is_walked_when_it_parses(r: Redactor) -> None:
    out = r.message(console('{"uid":"u1","lat":51.50735,"state":"ready"}'))
    value = json.loads(out["params"]["args"][0]["value"])
    assert is_token(value["uid"]) and value["lat"] != 51.50735 and value["state"] == "ready"
    entry = {"method": "Log.entryAdded", "params": {"entry": {"text": '["a","b"]'}}}
    assert json.loads(r.message(entry)["params"]["entry"]["text"]) == ["a", "b"]
    # Text that only starts like JSON still gets the pattern pass, not an error.
    cut = r.message(console('{"uid":"u1","ip":"80.249.28.178","lat":51.5'))
    assert "80.249.28.178" not in cut["params"]["args"][0]["value"]
    plain = r.message(console("[Violation] 'setTimeout' handler took 55ms"))
    assert plain["params"]["args"][0]["value"] == "[Violation] 'setTimeout' handler took 55ms"


def test_deeply_nested_json_text_does_not_crash(r: Redactor) -> None:
    deep = "[" * 100_000 + "]" * 100_000
    assert r.message(body_reply(deep))["result"]["body"] == "<200000 chars redacted>"


PUBLIC_V6 = "2a00:1450:4009:81e::200e"
EUI64_V6 = "fe80::aa:bbff:fecc:ddee"


def test_ipv6_in_text_is_mapped(r: Redactor) -> None:
    out = r.text(
        f"connect {PUBLIC_V6}, then {EUI64_V6}: refused; full 2001:db9:85a3:0:0:8a2e:370:7334."
    )
    assert PUBLIC_V6 not in out and "ddee" not in out and "8a2e" not in out
    assert out.count("203.0.113.") == 3 and out.endswith(".")
    assert r.text(f"from {PUBLIC_V6}") == r.text(f"from {PUBLIC_V6}")  # stable
    assert r.text(f"peer={PUBLIC_V6};x") == f"peer={r.ip(PUBLIC_V6)};x"
    assert r.ip(f"[{PUBLIC_V6}]") == r.ip(PUBLIC_V6.upper())  # one address, one stand-in
    assert PUBLIC_V6 not in r.text(f"ip:{PUBLIC_V6}")


def test_ipv6_in_urls_paths_and_short_values(r: Redactor) -> None:
    out = r.url(f"https://[{PUBLIC_V6}]:8443/sync?x=1")
    assert "200e" not in out and out.endswith(":8443/sync?x=1")
    assert r.url("ws://[::1]:9222/devtools/browser") == "ws://[::1]:9222/devtools/browser"
    out = r.url(f"https://rr3.c.2mdn.net/videoplayback/mip/{PUBLIC_V6}/mm/42")
    assert "200e" not in out and out.endswith("/mm/42")
    out = r.url("https://x.example/p?peer=2a00:1450::1&gdpr=1")  # 12 chars: once "harmless"
    assert "2a00" not in out and out.endswith("&gdpr=1")
    assert "200e" not in r.string(f"[{PUBLIC_V6}]", "remoteIPAddress")


def test_ipv6_pattern_leaves_ordinary_text_alone(r: Redactor) -> None:
    ordinary = [
        "started 12:34:56 and ended 01:02:03.456",
        "exif 2025:01:02 10:20:30",
        "mac aa:bb:cc:dd:ee:ff, fingerprint " + ":".join(["AB"] * 32),
        "std::vector<int> and Foo::Bar::baz and Face::Dead",
        "colour #a1b2c3; color:#ABCDEF; ratio 16:9",
        "[12345:0101/120000.123:ERROR:gpu_process_host.cc(953)] GPU process exited",
        "loopback ::1 and fe80::1 and ::",
        "ipv4 10.0.0.1 and version 10.0.19045.5555",
    ]
    for text in ordinary:
        assert r.text(text) == text, text
        assert check_text(text) == [], text


def test_check_flags_ipv6_and_passes_mapped_output(r: Redactor) -> None:
    assert "IPv6 address" in check_text(f"peer {PUBLIC_V6} gone")
    assert "IPv6 address" in check_text(f"peer {EUI64_V6} gone")
    assert check_text(r.text(f"peer {PUBLIC_V6} and {EUI64_V6} gone")) == []


def test_ipv6_scan_stays_fast_on_long_colon_runs(r: Redactor) -> None:
    import time

    noise = ("a:" * 50_000) + ("1::" * 20_000) + "A1b2C3d4" * 20_000
    start = time.perf_counter()
    r.text(noise)
    check_text(noise)
    assert time.perf_counter() - start < 3.0


def test_unix_home_paths_lose_the_username(r: Redactor) -> None:
    mac = r.text("open /Users/jdoe/Library/Application Support/Medal/log.txt failed")
    assert "jdoe" not in mac and "/Users/user/Library" in mac
    linux = r.text('{"cwd":"/home/jdoe/.config/medal"}')
    assert "jdoe" not in linux and "/home/user/.config" in linux
    assert r.url("file:///Users/jdoe/app/x.js") == "file:///Users/user/app/x.js"
    assert "jdoe" not in r.text(r"C:\Users\jdoe\AppData")  # the Windows form still works
    # Web paths that merely contain /home/ or /Users/ stay intact.
    for url in ("https://medal.tv/home/feed", "https://api.example.com/v1/Users/me"):
        assert r.text(f"GET {url} 200") == f"GET {url} 200"


def test_check_flags_unix_home_paths(r: Redactor) -> None:
    for text in ("/Users/jdoe/Library/x", "cwd /home/jdoe/.config", "file:///Users/jdoe/x.js"):
        assert "user path" in check_text(text), text
    assert check_text(r.text("/Users/jdoe/Library/x and /home/jdoe/y")) == []
    assert check_text("https://medal.tv/home/feed and /Users/user/x") == []


def test_sensitive_headers_are_tokenised_even_when_short(r: Redactor) -> None:
    out = r.headers(
        {
            "Authorization": "Bearer abc",
            "Proxy-Authorization": "Basic eA==",
            "x-api-key": "abcd1234",
            "X-Auth-Token": "t",
            "x-custom-flag": "on",
        }
    )
    for name in ("Authorization", "Proxy-Authorization", "x-api-key", "X-Auth-Token"):
        assert is_token(out[name]), name
    assert out["x-custom-flag"] == "on"
    text = r.headers_text("Authorization: Bearer abc\r\nx-api-key: abcd1234\r\nvary: Origin")
    assert "abc" not in text and "abcd1234" not in text and "vary: Origin" in text


def test_check_flags_precise_coordinates_left_in_text(r: Redactor) -> None:
    cut = '{"geo":{"lat":51.50735,"lon":-0.12776'  # cut off, so it never parsed as JSON
    assert "coordinates" in check_text(cut)
    assert check_text(r.body(cut + "}}")) == []
    scrubbed = r.text(cut)  # the pattern pass covers what the JSON walk cannot reach
    assert "51.50735" not in scrubbed and "0.12776" not in scrubbed
    assert check_text(scrubbed) == []
    assert r.text(cut) == scrubbed and json.loads(r.body(cut + "}}"))["geo"]["lat"] == float(
        scrubbed.split('"lat":')[1].split(",")[0]
    )
    assert check_text('{"lat":0,"w":300.0,"version":"1.2.3456"}') == []


def test_gitignore_covers_private_outputs_but_not_the_fixture() -> None:
    root = Path(__file__).resolve().parents[1]
    git = shutil.which("git")
    if git is None or not (root / ".git").exists():
        pytest.skip("needs a git checkout")

    def ignored(path: str) -> bool:
        # --no-index reports what the patterns match even for a tracked file.
        done = subprocess.run([git, "check-ignore", "--no-index", "-q", path], cwd=root)
        return done.returncode == 0

    for private in ("ads.har", "kueez.har", "winad.db", "winad.db-wal", "winad.db-shm"):
        assert ignored(private), private
    assert ignored("captures/2026-12-05/cdp.jsonl.gz")
    assert not ignored("tests/fixtures/medal-startup-45s.redacted.jsonl.gz")
