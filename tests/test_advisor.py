"""Advisor A0: providers, config and `winad ask`, with a fake transport (no network)."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from winad.advisor import ask as advisor_ask
from winad.advisor.config import (
    AdvisorConfig,
    AdvisorConfigError,
    load_config,
    parse_config,
    save_config,
)
from winad.advisor.http import HttpRequest, HttpResponse, NoRedirect
from winad.advisor.providers import (
    FALLBACK_BETA,
    Message,
    ProviderError,
    build,
    is_loopback_url,
)
from winad.cli.main import app

KEY = "sk-test-0123456789abcdefWXYZ"
STARTUP = Path(__file__).parent / "fixtures" / "medal-startup-45s.redacted.jsonl.gz"


class FakeTransport:
    def __init__(self, *responses: HttpResponse) -> None:
        self.responses = list(responses)
        self.sent: list[HttpRequest] = []

    def __call__(self, req: HttpRequest, timeout: float) -> HttpResponse:
        self.sent.append(req)
        return self.responses.pop(0)


def ok(payload: Any) -> HttpResponse:
    return HttpResponse(200, json.dumps(payload).encode())


def keys(values: dict[str, str]):
    return lambda name: (values.get(name), "env" if name in values else None)


# -- config ---------------------------------------------------------------------------------


def test_defaults_are_local() -> None:
    cfg = load_config()
    assert cfg.provider == "local"
    assert cfg.effective_base_url == "http://localhost:11434/v1"
    assert cfg.effective_model == "qwen2.5:7b-instruct"


def test_config_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "advisor.yaml"
    save_config(AdvisorConfig(provider="anthropic", model="claude-haiku-5-5"), path)
    cfg = load_config(path)
    assert (cfg.provider, cfg.model) == ("anthropic", "claude-haiku-5-5")
    assert "key" not in path.read_text().lower()


@pytest.mark.parametrize(
    "raw",
    [{"provider": "deepseek"}, {"api_key": "x"}, {"max_tokens": 0}, {"timeout": "soon"}, ["x"]],
)
def test_bad_config_is_refused(raw: Any) -> None:
    with pytest.raises(AdvisorConfigError):
        parse_config(raw)


def test_switching_provider_drops_the_other_providers_model() -> None:
    cfg = AdvisorConfig(model="qwen2.5:14b-instruct").with_overrides("anthropic")
    assert cfg.effective_model == "claude-opus-5-5"
    assert cfg.effective_base_url == "https://api.anthropic.com"


# -- providers ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "local"),
    [
        ("http://localhost:11434/v1", True),
        ("http://127.0.0.1:1234/v1", True),
        ("http://[::1]:1234/v1", True),
        ("http://ollama.localhost/v1", True),
        ("http://192.168.1.20:11434/v1", False),
        ("https://api.openai.com/v1", False),
        ("http://localhost.evil.com/v1", False),
        ("file:///etc/passwd", False),
    ],
)
def test_loopback(url: str, local: bool) -> None:
    assert is_loopback_url(url) is local


def test_local_refuses_a_remote_base_url() -> None:
    with pytest.raises(ProviderError, match="only talks to this machine"):
        build(AdvisorConfig(base_url="https://api.openai.com/v1"))


def test_cloud_needs_a_key_and_https() -> None:
    with pytest.raises(ProviderError, match="ANTHROPIC_API_KEY"):
        build(AdvisorConfig(provider="anthropic"), lookup=keys({}))
    with pytest.raises(ProviderError, match="https"):
        build(
            AdvisorConfig(provider="openai", base_url="http://api.example.com/v1"),
            lookup=keys({"OPENAI_API_KEY": KEY}),
        )


def test_local_chat_sends_openai_format_without_a_key() -> None:
    t = FakeTransport(
        ok({"model": "qwen", "choices": [{"message": {"content": "Hi"}, "finish_reason": "stop"}]})
    )
    p = build(AdvisorConfig(), transport=t)
    reply = p.chat("sys", [Message("user", "q")], 100)
    assert reply.text == "Hi" and reply.stop_reason == "stop"
    req = t.sent[0]
    assert req.method == "POST" and req.url == "http://localhost:11434/v1/chat/completions"
    assert "Authorization" not in req.headers
    body = req.json()
    assert body["messages"][0] == {"role": "system", "content": "sys"}
    assert body["max_tokens"] == 100


def test_openai_chat_uses_bearer_and_max_completion_tokens() -> None:
    t = FakeTransport(ok({"choices": [{"message": {"content": "A"}, "finish_reason": "length"}]}))
    p = build(
        AdvisorConfig(provider="openai", model="m1"),
        transport=t,
        lookup=keys({"OPENAI_API_KEY": KEY}),
    )
    assert p.chat("s", [Message("user", "q")], 50).stop_reason == "length"
    assert t.sent[0].headers["Authorization"] == f"Bearer {KEY}"
    assert t.sent[0].json()["max_completion_tokens"] == 50


def test_openai_without_a_model_says_how_to_pick_one() -> None:
    p = build(
        AdvisorConfig(provider="openai"),
        transport=FakeTransport(),
        lookup=keys({"OPENAI_API_KEY": KEY}),
    )
    with pytest.raises(ProviderError, match="advisor check"):
        p.chat("s", [Message("user", "q")], 10)


def test_anthropic_chat_request_and_reply() -> None:
    t = FakeTransport(
        ok(
            {
                "model": "claude-opus-5-5",
                "stop_reason": "end_turn",
                "content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": "Yes."}],
                "usage": {"input_tokens": 10, "output_tokens": 2},
            }
        )
    )
    p = build(
        AdvisorConfig(provider="anthropic"), transport=t, lookup=keys({"ANTHROPIC_API_KEY": KEY})
    )
    reply = p.chat("sys", [Message("user", "q")], 4096)
    assert reply.text == "Yes." and not reply.refused
    req = t.sent[0]
    assert req.url == "https://api.anthropic.com/v1/messages"
    assert req.headers["x-api-key"] == KEY
    assert req.headers["anthropic-version"] == "2023-06-01"
    assert req.headers["anthropic-beta"] == FALLBACK_BETA
    body = req.json()
    assert body["system"] == "sys" and body["fallbacks"] == "default"
    assert "temperature" not in body
    assert KEY not in repr(req)


def test_anthropic_fallbacks_only_for_models_that_take_them() -> None:
    t = FakeTransport(ok({"content": [], "stop_reason": "refusal"}))
    p = build(
        AdvisorConfig(provider="anthropic", model="claude-haiku-5-5"),
        transport=t,
        lookup=keys({"ANTHROPIC_API_KEY": KEY}),
    )
    assert p.chat("s", [Message("user", "q")], 10).refused
    assert "anthropic-beta" not in t.sent[0].headers
    assert "fallbacks" not in t.sent[0].json()


def test_check_lists_models_and_pages() -> None:
    t = FakeTransport(
        ok({"data": [{"id": "claude-opus-5-5"}], "has_more": True, "last_id": "claude-opus-5-5"}),
        ok({"data": [{"id": "claude-haiku-5-5"}], "has_more": False}),
    )
    p = build(
        AdvisorConfig(provider="anthropic"), transport=t, lookup=keys({"ANTHROPIC_API_KEY": KEY})
    )
    result = p.check()
    assert result.ok and result.models == ["claude-haiku-5-5", "claude-opus-5-5"]
    assert all(r.method == "GET" for r in t.sent)
    assert "after_id=claude-opus-5-5" in t.sent[1].url


def test_check_reports_a_refused_key_without_the_key() -> None:
    body = json.dumps({"error": {"message": f"invalid x-api-key {KEY}"}}).encode()
    t = FakeTransport(HttpResponse(401, body, "HTTP 401"))
    p = build(
        AdvisorConfig(provider="anthropic"), transport=t, lookup=keys({"ANTHROPIC_API_KEY": KEY})
    )
    result = p.check()
    assert not result.ok and result.error
    assert "refused" in result.error and KEY not in result.error


def test_check_flags_a_model_the_key_cannot_use() -> None:
    t = FakeTransport(ok({"data": [{"id": "gpt-a"}]}))
    p = build(
        AdvisorConfig(provider="openai", model="gpt-z"),
        transport=t,
        lookup=keys({"OPENAI_API_KEY": KEY}),
    )
    result = p.check()
    assert not result.ok and "gpt-z" in (result.error or "")


def test_local_server_down_says_so() -> None:
    t = FakeTransport(HttpResponse(None, b"", "URLError: refused"))
    result = build(AdvisorConfig(), transport=t).check()
    assert not result.ok and "Ollama" in (result.error or "")


def test_redirects_are_never_followed() -> None:
    assert (
        NoRedirect().redirect_request(None, None, 302, "Found", {}, "https://evil.example/") is None
    )


# -- winad ask ------------------------------------------------------------------------------


def _tiny_store(path: Path) -> None:
    from winad.storage.db import Store

    Store(path).close()  # creates the schema
    db = sqlite3.connect(path)
    db.execute(
        "INSERT INTO sessions (id, profile, started_at, ended_at) VALUES (1, 'medal', 1000, 1600)"
    )
    db.execute(
        "INSERT INTO runs (id, session_id, started_at, app_version) VALUES (1, 1, 1000, '4.1')"
    )
    for i, (url, host, vendor, cat, status) in enumerate(
        [
            (
                "https://c.amazon-adsystem.com/e/dtb/bid?uid=SECRET1",
                "c.amazon-adsystem.com",
                "Amazon",
                "ssp",
                200,
            ),
            ("https://ib.adnxs.com/ut/v3/prebid?id=SECRET2", "ib.adnxs.com", "Xandr", "ssp", 500),
            ("https://medal.tv/api/x", "medal.tv", None, None, 200),
        ]
    ):
        db.execute(
            "INSERT INTO requests (run_id, request_id, seq, hop, kind, url, host, vendor, category,"
            " status, outcome) VALUES (1, ?, 0, 0, 'http', ?, ?, ?, ?, ?, 'finished')",
            (f"r{i}", url, host, vendor, cat, status),
        )
    db.execute(
        "INSERT INTO ad_events (run_id, library, library_version, type, bidder, wall_time)"
        " VALUES (1, 'prebid', '9.53.0', 'bidResponse', 'appnexus', 1100)"
    )
    db.commit()
    db.close()


def test_session_context_is_aggregate_only(tmp_path: Path) -> None:
    path = tmp_path / "winad.db"
    _tiny_store(path)
    with advisor_ask.connect_ro(path) as db:
        ctx = advisor_ask.session_context(db, advisor_ask.resolve_session(db, None))
    assert ctx["session"] == 1 and ctx["minutes"] == 10.0
    assert ctx["requests"] == 3 and ctx["ad_requests"] == 2 and ctx["failed_requests"] == 1
    assert ctx["ad_libraries"] == ["prebid 9.53.0"]
    assert {v["vendor"] for v in ctx["vendors_by_requests"]} == {"Amazon", "Xandr"}
    text = json.dumps(ctx)
    assert "SECRET" not in text and "http" not in text and "adnxs" not in text


def test_missing_session_and_empty_question(tmp_path: Path) -> None:
    path = tmp_path / "winad.db"
    with pytest.raises(advisor_ask.SessionNotFound):
        advisor_ask.connect_ro(path)
    _tiny_store(path)
    with advisor_ask.connect_ro(path) as db, pytest.raises(advisor_ask.SessionNotFound):
        advisor_ask.resolve_session(db, 9)
    with pytest.raises(ValueError):
        advisor_ask.build_prompt("  ", {})


def test_cli_dry_run_sends_nothing(tmp_path: Path, no_network: None) -> None:
    path = tmp_path / "winad.db"
    _tiny_store(path)
    out = CliRunner().invoke(
        app,
        ["ask", "Why no Amazon bids?", "--dry-run", "--provider", "anthropic", "--db", str(path)],
    )
    assert out.exit_code == 0, out.output
    assert "Would send to anthropic" in out.output and "Why no Amazon bids?" in out.output
    assert "leaves this machine" in out.output
    assert "SECRET" not in out.output


def test_describe_dry_run_is_short_and_caps_long_lists() -> None:
    context = {
        "session": 18, "profile": "medal", "started_at": "2026-12-17T14:27:24Z",
        "ended_at": "2026-12-17T14:32:12Z", "minutes": 4.8, "runs": 1, "app_versions": [],
        "requests": 3812, "ad_requests": 3440, "failed_requests": 77,
        "ad_libraries": ["prebid v11.43.0"], "prebid_events": {"bidWon": 5},
        "prebid_bidders": [{"bidder": f"b{i}", "bids": i, "wins": 0} for i in range(9)],
        "vendors_by_requests": [],
    }  # fmt: skip
    text = advisor_ask.describe_dry_run(
        target="local (http://localhost:11434/v1, model m)", local=True, question=" Why? ",
        context=context, system="x" * 1200, tool_names=["findings"],
    )  # fmt: skip
    assert "Question: Why?" in text and "3,812 requests, 3,440 ad requests, 77 failed" in text
    assert "b5 5/0 and 3 more" in text and "b6" not in text
    assert "app versions: none recorded" in text and "(1,200 characters)" in text
    assert "Top vendors" not in text and len(text.splitlines()) < 25


def test_cli_ask_without_a_key_fails_cleanly(tmp_path: Path, no_network: None) -> None:
    path = tmp_path / "winad.db"
    _tiny_store(path)
    out = CliRunner().invoke(app, ["ask", "hi", "--provider", "openai", "--db", str(path)])
    assert out.exit_code == 1 and "OPENAI_API_KEY" in out.output


def test_cli_ask_with_a_fake_provider(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import winad.advisor.http as http

    path = tmp_path / "winad.db"
    _tiny_store(path)
    t = FakeTransport(
        ok({"choices": [{"message": {"content": "Prebid 9.53.0."}, "finish_reason": "stop"}]})
    )
    monkeypatch.setattr(http, "urllib_transport", t)
    import winad.advisor.providers as providers

    monkeypatch.setattr(providers, "urllib_transport", t)
    out = CliRunner().invoke(app, ["ask", "What Prebid version?", "--db", str(path)])
    assert out.exit_code == 0, out.output
    assert "Prebid 9.53.0." in out.output
    assert "What Prebid version?" in t.sent[0].json()["messages"][1]["content"]


@pytest.mark.skipif(not STARTUP.exists(), reason="fixture not generated")
def test_context_on_the_recorded_fixture(tmp_path: Path) -> None:
    from winad.analysis.run import analyse_session
    from winad.capture.offline import replay_recording
    from winad.storage.db import Store

    db_path = tmp_path / "winad.db"
    session_id, _, _ = asyncio.run(replay_recording(STARTUP, db_path))
    store = Store(db_path)
    analyse_session(store, session_id)
    store.close()
    with advisor_ask.connect_ro(db_path) as db:
        ctx = advisor_ask.session_context(db, session_id)
    assert ctx["requests"] > 0 and ctx["vendors_by_requests"]
    assert "://" not in json.dumps(ctx)
