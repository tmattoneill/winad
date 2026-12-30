"""Advisor A1: read-only tools, the redactor and the tool loop (fake providers, no network)."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from winad.advisor import loop
from winad.advisor import tools as advisor_tools
from winad.advisor.config import AdvisorConfig
from winad.advisor.http import HttpRequest, HttpResponse
from winad.advisor.providers import build
from winad.advisor.redact import ResultRedactor
from winad.cli.main import app

KEY = "sk-test-0123456789abcdefWXYZ"
STARTUP = Path(__file__).parent / "fixtures" / "medal-startup-45s.redacted.jsonl.gz"
needs_fixture = pytest.mark.skipif(not STARTUP.exists(), reason="fixture not generated")

# Private values planted in the tiny store; none may reach a model.
SECRETS = (
    "SECRETUID0123456789",
    "matt.private@example.com",
    "86.12.34.56",
    "C:\\Users\\mattsecret",
    "gameslug-private",
)


class Scripted:
    """A fake model server: answers each request with the next scripted response body."""

    def __init__(self, *bodies: dict[str, Any]) -> None:
        self.bodies = list(bodies)
        self.sent: list[HttpRequest] = []

    def __call__(self, req: HttpRequest, timeout: float) -> HttpResponse:
        self.sent.append(req)
        body = self.bodies.pop(0) if self.bodies else self.bodies_end()
        return HttpResponse(200, json.dumps(body).encode())

    def bodies_end(self) -> dict[str, Any]:
        raise AssertionError("the loop called the model more times than scripted")


def anthropic_tool(
    *calls: tuple[str, str, dict[str, Any]], thinking: bool = True
) -> dict[str, Any]:
    content: list[dict[str, Any]] = []
    if thinking:
        content.append({"type": "thinking", "thinking": "", "signature": "sig-abc"})
    content += [{"type": "tool_use", "id": cid, "name": n, "input": a} for cid, n, a in calls]
    return {
        "model": "claude-opus-5-5",
        "stop_reason": "tool_use",
        "content": content,
        "usage": {"input_tokens": 100, "output_tokens": 10},
    }


def anthropic_text(text: str) -> dict[str, Any]:
    return {
        "model": "claude-opus-5-5",
        "stop_reason": "end_turn",
        "content": [{"type": "text", "text": text}],
        "usage": {"input_tokens": 200, "output_tokens": 20},
    }


def openai_tool(*calls: tuple[str, str, Any]) -> dict[str, Any]:
    return {
        "model": "qwen",
        "choices": [
            {
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": cid,
                            "type": "function",
                            "function": {
                                "name": n,
                                "arguments": a if isinstance(a, str) else json.dumps(a),
                            },
                        }
                        for cid, n, a in calls
                    ],
                },
            }
        ],
    }


def openai_text(text: str) -> dict[str, Any]:
    return {
        "model": "qwen",
        "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": text}}],
    }


def anthropic(t: Scripted):
    return build(
        AdvisorConfig(provider="anthropic"),
        transport=t,
        lookup=lambda n: (KEY, "env") if n == "ANTHROPIC_API_KEY" else (None, None),
    )


def local(t: Scripted):
    return build(AdvisorConfig(), transport=t)


def sent_text(t: Scripted) -> str:
    return "\n".join((r.body or b"").decode() for r in t.sent)


# -- stores ------------------------------------------------------------------------------------


def tiny_store(path: Path) -> Path:
    from winad.storage.db import Store

    Store(path).close()
    db = sqlite3.connect(path)
    db.execute(
        "INSERT INTO sessions (id, profile, started_at, ended_at) VALUES (1, 'medal', 1000, 1600)"
    )
    db.execute("INSERT INTO runs (id, session_id, started_at) VALUES (1, 1, 1000)")
    rows = [
        (
            f"https://c.amazon-adsystem.com/e/dtb/bid?uid={SECRETS[0]}&pid=1",
            "c.amazon-adsystem.com",
            "Amazon Publisher Services",
            "ssp",
            200,
            None,
        ),
        (
            f"https://ib.adnxs.com/ut/v3/prebid?email={SECRETS[1]}",
            "ib.adnxs.com",
            "Microsoft (Xandr)",
            "ssp",
            500,
            f"failed for {SECRETS[1]} at {SECRETS[2]}",
        ),
        (
            f"https://api-v2.medal.tv/categories/{SECRETS[4]}",
            "api-v2.medal.tv",
            None,
            None,
            200,
            None,
        ),
        (f"file:///{SECRETS[3]}/AppData/x.js", None, None, None, None, f"path {SECRETS[3]}\\x"),
    ]
    for i, (url, host, vendor, cat, status, err) in enumerate(rows):
        db.execute(
            "INSERT INTO requests (run_id, request_id, seq, hop, kind, url, host, vendor, category,"
            " status, outcome, error_text, wall_time) VALUES (1, ?, 0, 0, 'http', ?, ?, ?, ?, ?, 'finished', ?, ?)",
            (f"r{i}", url, host, vendor, cat, status, err, 1001 + i),
        )
    for t, bidder in (
        ("bidRequested", "appnexus"),
        ("bidResponse", "appnexus"),
        ("bidWon", "appnexus"),
    ):
        db.execute(
            "INSERT INTO ad_events (run_id, library, library_version, instance, type, bidder, auction_id, wall_time)"
            " VALUES (1, 'prebid', '9.53.0', 'pbjs', ?, ?, 'a1', 1100)",
            (t, bidder),
        )
    db.commit()
    db.close()
    return path


@pytest.fixture
def tiny(tmp_path: Path) -> Iterator[advisor_tools.ToolContext]:
    ctx = advisor_tools.ToolContext.open(tiny_store(tmp_path / "w.db"), 1)
    yield ctx
    ctx.close()


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if not STARTUP.exists():
        pytest.skip("fixture not generated")
    from winad.analysis.run import analyse_session
    from winad.capture.offline import replay_recording
    from winad.storage.db import Store

    db = tmp_path_factory.mktemp("rec") / "winad.db"
    session_id, _, _ = asyncio.run(replay_recording(STARTUP, db))
    store = Store(db)
    analyse_session(store, session_id)
    store.close()
    return db


@pytest.fixture
def rec(recorded: Path) -> Iterator[advisor_tools.ToolContext]:
    ctx = advisor_tools.ToolContext.open(recorded, 1)
    yield ctx
    ctx.close()


# -- redactor ----------------------------------------------------------------------------------


def test_redactor_scrubs_private_values_and_keeps_ad_names() -> None:
    red = ResultRedactor()
    out = red(
        {
            "url": f"https://c.amazon-adsystem.com/e/dtb/bid?uid={SECRETS[0]}&pid=1",
            "error_text": f"failed for {SECRETS[1]} from {SECRETS[2]}",
            "note": f"see {SECRETS[3]}\\file",
            "cookies": "a=b",
            "headers": {"Cookie": "x"},
            "vendor": "Amazon Publisher Services",
            "gpt_path": "/22887417833/medaltv_desktop_336x280_1",
            "sizes": ["300x250"],
            "cpm": 1.25,
            "lat": 51.50735,
        }
    )
    text = json.dumps(out)
    for s in SECRETS[:4]:
        assert s not in text
    assert "cookies" not in out and "headers" not in out
    assert out["vendor"] == "Amazon Publisher Services"
    assert out["gpt_path"] == "/22887417833/medaltv_desktop_336x280_1"
    assert out["sizes"] == ["300x250"] and out["cpm"] == 1.25 and out["lat"] == 51.5
    assert out["url"].startswith("https://c.amazon-adsystem.com/e/dtb/bid?uid=rdx")


def test_redactor_tokens_are_stable_and_reversible() -> None:
    red = ResultRedactor()
    a = red.string("auction 3f2c9a1e-77b0-4d1c-9c2e-0a1b2c3d4e5f")
    b = red.string("3f2c9a1e-77b0-4d1c-9c2e-0a1b2c3d4e5f")
    token = b
    assert token.startswith("rdx") and token in a
    assert red.unredact({"auction_id": token}) == {
        "auction_id": "3f2c9a1e-77b0-4d1c-9c2e-0a1b2c3d4e5f"
    }
    assert red.unredact("rdx00000000") == "rdx00000000"  # unknown tokens stay as they are


# -- tools -------------------------------------------------------------------------------------


def test_schemas_are_closed_objects() -> None:
    names = [s["name"] for s in advisor_tools.schemas()]
    assert len(names) == len(set(names)) == len(advisor_tools.TOOLS)
    for s in advisor_tools.schemas():
        assert s["input_schema"]["type"] == "object"
        assert s["input_schema"]["additionalProperties"] is False
        assert set(s["input_schema"]["required"]) <= set(s["input_schema"]["properties"])


@pytest.mark.parametrize(
    ("name", "args", "error"),
    [
        ("nope", {}, "No tool"),
        ("findings", {"colour": "red"}, "Unknown arguments"),
        ("findings", {"severity": "fatal"}, "must be one of"),
        ("vendor_activity", {}, "name is required"),
        ("list_sessions", {"limit": "many"}, "whole number"),
        ("session_summary", {"session": 99}, "No session 99"),
        ("vendor_activity", {"name": "zzzzqqq"}, "No vendor matches"),
        ("findings", ["x"], "JSON object"),
    ],
)
def test_bad_tool_calls_are_explained(
    tiny: advisor_tools.ToolContext, name: str, args: Any, error: str
) -> None:
    with pytest.raises(advisor_tools.ToolError, match=error):
        advisor_tools.run(tiny, name, args)


def test_prebid_version_is_answered(tiny: advisor_tools.ToolContext) -> None:
    out = advisor_tools.run(tiny, "prebid_info", {})
    assert {"library": "prebid", "version": "9.53.0", "instances": 1, "events": 3} in out[
        "libraries"
    ]


def test_search_requests_hides_first_party_paths(tiny: advisor_tools.ToolContext) -> None:
    out = advisor_tools.run(tiny, "search_requests", {"query": ""})
    assert out["total"] == 4 and out["failed"] == 1
    urls = [r["url"] for r in out["first_rows"]]
    assert "https://api-v2.medal.tv/..." in urls
    assert SECRETS[4] not in json.dumps(out)
    amazon = advisor_tools.run(tiny, "search_requests", {"query": "host:amazon-adsystem"})
    assert amazon["total"] == 1 and amazon["by_vendor"] == {"Amazon Publisher Services": 1}
    bad = advisor_tools.run(tiny, "search_requests", {"query": "colour:red"})
    assert bad["query_errors"]


@needs_fixture
def test_every_tool_runs_on_the_recorded_session(rec: advisor_tools.ToolContext) -> None:
    red = ResultRedactor()
    args = {
        "vendor_activity": {"name": "amazon"},
        "classify_host": {"host": "c.amazon-adsystem.com"},
        "search_requests": {"query": "cat:ssp"},
    }
    for tool in advisor_tools.TOOLS:
        if tool.name == "auction_detail" or tool.public:
            continue  # reference_search reads the reference pack, not the session
        out = red(advisor_tools.run(rec, tool.name, args.get(tool.name, {})))
        text = json.dumps(out)
        assert len(text) < 40_000, tool.name
    first = red(advisor_tools.run(rec, "list_auctions", {}))["items"][0]["id"]
    detail = advisor_tools.run(rec, "auction_detail", red.unredact({"auction_id": first}))
    assert detail["auction"]["ad_units"]


@needs_fixture
def test_golden_amazon_question(rec: advisor_tools.ToolContext) -> None:
    """ "Why am I not seeing requests from Amazon?": the vendor's rules and activity, then
    its requests, reach the model; the answer comes back with the steps."""
    t = Scripted(
        anthropic_tool(("c1", "vendor_activity", {"name": "amazon"})),
        anthropic_tool(("c2", "search_requests", {"query": "host:amazon-adsystem"})),
        anthropic_text("Amazon sent 10 requests."),
    )
    answer = loop.run(
        anthropic(t), "Why am I not seeing requests from Amazon?", rec, max_tokens=1000
    )
    assert answer.text == "Amazon sent 10 requests." and answer.stop == "answered"
    assert [s.tool for s in answer.steps] == ["vendor_activity", "search_requests"]
    assert all(s.ok for s in answer.steps)
    last = t.sent[2].json()["messages"]
    result = last[-1]["content"][0]
    assert result["type"] == "tool_result" and result["tool_use_id"] == "c2"
    found = json.loads(result["content"])
    assert found["by_vendor"] == {"Amazon Publisher Services": 10}
    first_result = json.loads(last[2]["content"][0]["content"])
    assert "amazon-adsystem.com" in first_result["vendors"][0]["rules"]["host_suffix"]
    assert answer.usage == {"input_tokens": 400, "output_tokens": 40}


@needs_fixture
def test_golden_floor_question(rec: advisor_tools.ToolContext) -> None:
    t = Scripted(openai_tool(("c1", "floors", {})), openai_text("Floors run 0.01 to 0.02."))
    answer = loop.run(local(t), "What's the average floor CPM this session?", rec, max_tokens=500)
    assert answer.steps[0].tool == "floors" and answer.steps[0].ok
    msgs = t.sent[1].json()["messages"]
    assert msgs[-2]["tool_calls"][0]["function"]["name"] == "floors"  # the assistant turn, echoed
    tool_msg = msgs[-1]
    assert tool_msg["role"] == "tool" and tool_msg["tool_call_id"] == "c1"
    vendors = json.loads(tool_msg["content"])["vendors"]
    assert any(v["min"] is not None for v in vendors)


def test_golden_nothing_private_is_sent(tiny: advisor_tools.ToolContext) -> None:
    t = Scripted(
        anthropic_tool(("c1", "search_requests", {"query": ""}), ("c2", "session_summary", {})),
        anthropic_tool(("c3", "findings", {})),
        anthropic_text("Done."),
    )
    answer = loop.run(anthropic(t), "What failed?", tiny, max_tokens=500)
    assert answer.stop == "answered" and len(answer.steps) == 3
    text = sent_text(t)
    for s in SECRETS:
        assert s not in text, s
        assert json.dumps(s)[1:-1] not in text, s  # nor JSON-escaped
    assert KEY not in text
    assert "rdx" in text  # redacted, not dropped
    assert len(answer.sent) == 3 and answer.sent[0]["body"]["tools"]


# -- loop --------------------------------------------------------------------------------------


def test_anthropic_turns_are_echoed_unchanged(tiny: advisor_tools.ToolContext) -> None:
    t = Scripted(anthropic_tool(("c1", "prebid_info", {})), anthropic_text("9.53.0"))
    loop.run(anthropic(t), "Prebid version?", tiny, max_tokens=500)
    first, second = t.sent[0].json(), t.sent[1].json()
    assert {x["name"] for x in first["tools"]} == {x.name for x in advisor_tools.TOOLS}
    assistant = second["messages"][1]
    assert assistant["role"] == "assistant"
    assert (
        assistant["content"] == anthropic_tool(("c1", "prebid_info", {}))["content"]
    )  # thinking kept
    assert second["messages"][2]["content"][0]["tool_use_id"] == "c1"


def test_step_limit_stops_a_looping_model(tiny: advisor_tools.ToolContext) -> None:
    t = Scripted(*[openai_tool((f"c{i}", "list_sessions", {})) for i in range(3)])
    answer = loop.run(local(t), "loop forever", tiny, max_tokens=100, max_steps=3)
    assert answer.stop == "step_limit" and len(t.sent) == 3
    assert len(answer.steps) == 2  # the last turn's calls are not run
    assert t.sent[2].json()["messages"][-1] == {"role": "user", "content": loop.LAST_STEP}


def test_tool_call_limit(tiny: advisor_tools.ToolContext) -> None:
    t = Scripted(
        openai_tool(*[(f"c{i}", "list_sessions", {}) for i in range(4)]), openai_text("ok")
    )
    answer = loop.run(local(t), "q", tiny, max_tokens=100, max_tool_calls=2)
    assert [s.ok for s in answer.steps] == [True, True, False, False]
    results = [m for m in t.sent[1].json()["messages"] if m["role"] == "tool"]
    assert len(results) == 4 and "limit" in results[-1]["content"]


def test_bad_calls_go_back_to_the_model(tiny: advisor_tools.ToolContext) -> None:
    t = Scripted(
        openai_tool(
            ("c1", "no_such_tool", {}),
            ("c2", "findings", "{not json"),
            ("c3", "findings", {"severity": "x"}),
        ),
        openai_text("Sorry."),
    )
    answer = loop.run(local(t), "q", tiny, max_tokens=100)
    assert answer.text == "Sorry." and [s.ok for s in answer.steps] == [False, False, False]
    contents = [m["content"] for m in t.sent[1].json()["messages"] if m["role"] == "tool"]
    assert "No tool" in contents[0] and "not valid JSON" in contents[1] and "one of" in contents[2]


def test_a_tool_crash_is_contained(
    tiny: advisor_tools.ToolContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(ctx: Any, **kw: Any) -> dict[str, Any]:
        raise RuntimeError(f"secret detail {SECRETS[0]}")

    tool = advisor_tools.BY_NAME["list_sessions"]
    monkeypatch.setitem(
        advisor_tools.BY_NAME,
        "list_sessions",
        advisor_tools.Tool(tool.name, tool.description, tool.properties, boom),
    )
    t = Scripted(openai_tool(("c1", "list_sessions", {})), openai_text("ok"))
    answer = loop.run(local(t), "q", tiny, max_tokens=100)
    assert not answer.steps[0].ok and SECRETS[0] not in sent_text(t)


def test_no_tools_mode_sends_no_tools(tiny: advisor_tools.ToolContext) -> None:
    t = Scripted(openai_text("Plain."))
    answer = loop.run(local(t), "q", tiny, max_tokens=100, use_tools=False)
    assert answer.text == "Plain." and "tools" not in t.sent[0].json()


def test_long_results_are_cut(tiny: advisor_tools.ToolContext) -> None:
    t = Scripted(openai_tool(("c1", "session_summary", {})), openai_text("ok"))
    loop.run(local(t), "q", tiny, max_tokens=100, result_chars=200)
    content = [m for m in t.sent[1].json()["messages"] if m["role"] == "tool"][0]["content"]
    assert len(content) == 200 and content.endswith("narrower filter)")


# -- CLI ---------------------------------------------------------------------------------------


def test_cli_ask_shows_steps_and_saves_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import winad.advisor.providers as providers

    db = tiny_store(tmp_path / "winad.db")
    t = Scripted(openai_tool(("c1", "prebid_info", {})), openai_text("Prebid 9.53.0."))
    monkeypatch.setattr(providers, "urllib_transport", t)
    out = CliRunner().invoke(app, ["ask", "Which Prebid?", "--db", str(db)])
    assert out.exit_code == 0, out.output
    assert "> prebid_info" in out.output and "Prebid 9.53.0." in out.output
    history = loop.history_path().read_text(encoding="utf-8").splitlines()
    record = json.loads(history[-1])
    assert record["question"] == "Which Prebid?" and record["text"] == "Prebid 9.53.0."
    assert record["steps"][0]["tool"] == "prebid_info" and len(record["sent"]) == 2


def test_cli_dry_run_lists_tools(tmp_path: Path, no_network: None) -> None:
    db = tiny_store(tmp_path / "winad.db")
    out = CliRunner().invoke(app, ["ask", "q", "--dry-run", "--db", str(db)])
    assert out.exit_code == 0, out.output
    assert "Dry run: nothing was sent." in out.output
    assert "Tools the model may call (12)" in out.output and "search_requests" in out.output
    assert "stays on this machine" in out.output and "{" not in out.output
    assert SECRETS[0] not in out.output


def test_cli_dry_run_json_has_full_tool_schemas(tmp_path: Path, no_network: None) -> None:
    db = tiny_store(tmp_path / "winad.db")
    out = CliRunner().invoke(app, ["ask", "q", "--dry-run", "--json", "--db", str(db)])
    assert out.exit_code == 0, out.output
    first = json.loads(out.output)
    assert first["provider"] == "local" and len(first["tools"]) == 12
    assert all("name" in t and "input_schema" in t for t in first["tools"])
    assert first["messages"][0]["role"] == "user" and SECRETS[0] not in out.output


def test_cli_dry_run_without_tools_and_json_needs_dry_run(tmp_path: Path, no_network: None) -> None:
    db = tiny_store(tmp_path / "winad.db")
    out = CliRunner().invoke(app, ["ask", "q", "--dry-run", "--no-tools", "--db", str(db)])
    assert out.exit_code == 0 and "Tools: none (--no-tools)" in out.output
    out = CliRunner().invoke(app, ["ask", "q", "--json", "--db", str(db)])
    assert out.exit_code == 2 and "--json only works with --dry-run" in out.output
