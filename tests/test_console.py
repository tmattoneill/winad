import asyncio
from pathlib import Path

import pytest
from fakes import FakeConn

from winad.capture.console import TEXT_CAP, ConsoleCollector
from winad.capture.records import ConsoleRecord
from winad.cdp.recording import read_recording
from winad.cdp.remote import format_args, format_remote_object
from winad.cdp.replay import ReplayConnection

STARTUP = Path(__file__).parent / "fixtures" / "medal-startup-45s.redacted.jsonl.gz"


def make() -> tuple[ConsoleCollector, FakeConn, list[ConsoleRecord]]:
    conn = FakeConn()
    collector = ConsoleCollector(conn)
    collector.register()
    records: list[ConsoleRecord] = []
    collector.sinks.append(records.append)
    return collector, conn, records


def test_console_call() -> None:
    _, conn, records = make()
    frames = [
        {
            "functionName": "f",
            "url": "https://medal.tv/ads/x.js",
            "lineNumber": 10,
            "columnNumber": 4,
            "scriptId": "1",
        }
    ]
    conn.emit(
        "Runtime.consoleAPICalled",
        {
            "type": "warning",
            "args": [{"type": "string", "value": "PREBID"}, {"type": "number", "value": 3}],
            "timestamp": 1_795_869_514_418.5,
            "stackTrace": {"callFrames": frames},
        },
        "S1",
    )
    [r] = records
    assert (r.kind, r.level, r.text, r.session_id) == ("console", "warning", "PREBID 3", "S1")
    assert r.wall_time == pytest.approx(1_795_869_514.4185)
    assert r.url == "https://medal.tv/ads/x.js" and r.line == 10 and r.column == 4
    assert r.stack == [
        {
            "functionName": "f",
            "url": "https://medal.tv/ads/x.js",
            "lineNumber": 10,
            "columnNumber": 4,
        }
    ]


def test_exception() -> None:
    _, conn, records = make()
    conn.emit(
        "Runtime.exceptionThrown",
        {
            "timestamp": 1000.0,
            "exceptionDetails": {
                "text": "Uncaught",
                "url": "https://medal.tv/ads/b",
                "lineNumber": 3,
                "columnNumber": 7,
                "exception": {
                    "description": "SyntaxError: Identifier 'urlParams' has already been declared"
                },
            },
        },
        "S1",
    )
    [r] = records
    assert r.kind == "exception" and r.level == "error" and r.text.startswith("SyntaxError")
    assert r.wall_time == 1.0 and r.line == 3


def test_log_entry_links_to_its_request() -> None:
    _, conn, records = make()
    conn.emit(
        "Log.entryAdded",
        {
            "entry": {
                "source": "network",
                "level": "error",
                "text": "Failed to load resource: net::ERR_FAILED",
                "url": "https://api.rlcdn.com/x",
                "timestamp": 2000.0,
                "networkRequestId": "123.45",
            }
        },
        "S1",
    )
    [r] = records
    assert (r.kind, r.source, r.level, r.network_request_id) == (
        "log",
        "network",
        "error",
        "123.45",
    )


def test_long_text_capped() -> None:
    _, conn, records = make()
    conn.emit(
        "Runtime.consoleAPICalled",
        {"type": "log", "args": [{"type": "string", "value": "x" * (TEXT_CAP + 10)}]},
        None,
    )
    assert len(records[0].text) == TEXT_CAP and records[0].truncated


def test_format_remote_objects() -> None:
    assert format_remote_object({"type": "object", "value": {"a": 1}}) == '{"a": 1}'
    preview = {
        "type": "object",
        "subtype": None,
        "properties": [{"name": "bidder", "type": "string", "value": "ix"}],
        "overflow": True,
    }
    assert (
        format_remote_object({"type": "object", "className": "Object", "preview": preview})
        == "Object {bidder: ix, …}"
    )
    assert format_remote_object({"type": "undefined"}) == "undefined"
    assert (
        format_args(
            [{"type": "string", "value": "a"}, {"type": "number", "unserializableValue": "NaN"}]
        )
        == "a NaN"
    )


@pytest.mark.skipif(not STARTUP.exists(), reason="fixture not generated")
def test_fixture_console_counts() -> None:
    messages = read_recording(STARTUP)
    expected = sum(
        1
        for m in messages
        if m.method in ("Runtime.consoleAPICalled", "Runtime.exceptionThrown", "Log.entryAdded")
    )

    async def scenario():
        conn = ReplayConnection(messages)
        collector = ConsoleCollector(conn)
        collector.register()
        records: list[ConsoleRecord] = []
        collector.sinks.append(records.append)
        await conn.run()
        return records

    records = asyncio.run(scenario())
    assert len(records) == expected > 0
    assert any(r.kind == "exception" for r in records)
