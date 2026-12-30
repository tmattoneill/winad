"""The Advisor's tool loop (milestone A1): question in, answer out, tools in between.

The model sees the question and an aggregate session summary, then calls read-only tools
(`winad.advisor.tools`) to look further. Every tool result is redacted before it is sent.
Limits keep a confused model from looping: at most `max_steps` model calls and
`max_tool_calls` tool runs, and each result is cut to `result_chars`.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from winad.advisor import tools as advisor_tools
from winad.advisor.ask import build_prompt, session_context
from winad.advisor.providers import Item, Message, Provider, Reply, ToolResult, ToolResults
from winad.advisor.redact import ResultRedactor
from winad.configio import write_text_atomic
from winad.paths import data_dir

log = logging.getLogger(__name__)

SYSTEM_TOOLS = """You are the WinAd Advisor. WinAd observes the advertising traffic of a desktop \
app (Prebid.js, Prebid Server, Google Ad Manager, SSPs, video, identity and consent signals) and \
stores it in sessions. You help ad operations people find out what a session shows and why.

You get the question and a JSON summary of the session it is about. Call the tools to look \
further: findings, auctions, requests, Prebid config, a vendor's activity, floors, IDs and \
consent, and the ad server (ad_server: Google Ad Manager's ad units, key-values, line items \
and fill). reference_search looks things up in the Prebid docs and source, Prebid Server and the \
OpenRTB, TCF, GPP and VAST specifications, Google Publisher Tag's API, and WinAd's own price \
names and terms: use it when the answer turns on how Prebid or a bidder \
works, and name the source, path and ref you relied on. Its Prebid.js ref may differ from the \
version this session ran (prebid_info gives that); say so when it matters. Prefer one well-aimed call to many broad ones. Tool results are redacted: values that \
could identify the user appear as tokens like rdx1a2b3c4d. You may pass a token back to a tool \
(an auction id, say), but never guess what it stands for.

Answer from what the tools return. Name the numbers you rely on and where they come from (the \
tool, or the WinAd screen: Brief, Auctions, Requests, Creatives). When the session can't answer \
the question, say so and name what would (a filter, a screen, a new capture). Never invent \
numbers. Be brief and concrete."""

CUT = "\n... (cut: ask for fewer rows or a narrower filter)"
LAST_STEP = "Step limit reached. Answer now from what you have, without calling tools."


@dataclass
class Step:
    tool: str
    arguments: Any
    ok: bool
    chars: int
    error: str | None = None


@dataclass
class Answer:
    text: str
    model: str
    stop: str  # answered | cut_off | refused | step_limit
    session: int
    steps: list[Step] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)
    sent: list[dict[str, Any]] = field(default_factory=list)


def _add_usage(total: dict[str, int], usage: dict[str, Any]) -> None:
    for k, v in usage.items():
        if isinstance(v, int) and not isinstance(v, bool):
            total[k] = total.get(k, 0) + v


def _result_text(value: Any, limit: int) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return text if len(text) <= limit else text[: limit - len(CUT)] + CUT


def run(
    provider: Provider,
    question: str,
    ctx: advisor_tools.ToolContext,
    *,
    max_tokens: int,
    max_steps: int = 8,
    max_tool_calls: int = 24,
    result_chars: int = 12_000,
    use_tools: bool = True,
    on_step: Callable[[Step], None] | None = None,
) -> Answer:
    redactor = ResultRedactor()
    context = redactor(session_context(ctx.db, ctx.session_id))
    prompt = build_prompt(question, context)
    system = SYSTEM_TOOLS if use_tools else prompt.system
    schemas = advisor_tools.schemas() if use_tools else None
    items: list[Item] = list(prompt.messages)
    answer = Answer("", provider.model or "", "answered", ctx.session_id)
    first_sent = len(provider.sent)
    calls = 0
    reply: Reply | None = None
    for step in range(max(1, max_steps)):
        last = step == max_steps - 1
        if last and step > 0:
            items.append(Message("user", LAST_STEP))
        reply = provider.complete(system, items, max_tokens, schemas)
        _add_usage(answer.usage, reply.usage)
        items.append(reply)
        if reply.refused:
            answer.stop = "refused"
            break
        if not reply.tool_calls or not use_tools:
            answer.stop = "cut_off" if reply.stop_reason in {"max_tokens", "length"} else "answered"
            break
        if last:
            answer.stop = "step_limit"
            break
        results = []
        for call in reply.tool_calls:
            result = _run_call(
                ctx,
                redactor,
                call.name,
                call.arguments,
                call.error,
                calls,
                max_tool_calls,
                result_chars,
            )
            calls += 1
            step_info = Step(call.name, call.arguments, not result.is_error, len(result.content),
                             result.content if result.is_error else None)  # fmt: skip
            answer.steps.append(step_info)
            if on_step:
                on_step(step_info)
            results.append(ToolResult(call.id, call.name, result.content, result.is_error))
        items.append(ToolResults(results))
    answer.text = reply.text.strip() if reply else ""
    answer.model = reply.model if reply else answer.model
    answer.sent = provider.sent[first_sent:]
    return answer


@dataclass(frozen=True)
class _Out:
    content: str
    is_error: bool


def _run_call(
    ctx: advisor_tools.ToolContext,
    redactor: ResultRedactor,
    name: str,
    arguments: Any,
    parse_error: str | None,
    calls: int,
    max_calls: int,
    limit: int,
) -> _Out:
    if calls >= max_calls:
        return _Out("Tool call limit reached. Answer now from what you have.", True)
    if parse_error:
        return _Out(parse_error, True)
    try:
        value = advisor_tools.run(ctx, name, redactor.unredact(arguments))
    except advisor_tools.ToolError as e:
        return _Out(redactor.string(str(e)), True)
    except Exception:  # a tool bug must not end the conversation or leak a traceback
        log.exception("advisor tool %s failed", name)
        return _Out(f"The {name} tool failed inside WinAd. Try another tool.", True)
    tool = advisor_tools.BY_NAME.get(name)
    redact = redactor.public if tool is not None and tool.public else redactor
    return _Out(_result_text(redact(value), limit), False)


# -- history ----------------------------------------------------------------------------------


def history_path() -> Path:
    return data_dir() / "advisor" / "history.jsonl"


def save_history(answer: Answer, question: str, provider: str, path: Path | None = None) -> Path:
    """Append one exchange (question, answer, tools and every payload sent) to the private
    history file in the data folder. Never the session store."""
    path = path or history_path()
    from winad.advisor.history import record_id

    record = {
        "time": time.time(),
        "provider": provider,
        "question": question,
        **{k: v for k, v in asdict(answer).items()},
    }
    record["id"] = record_id(record)
    line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
    old = path.read_text(encoding="utf-8") if path.is_file() else ""
    write_text_atomic(path, old + line, backup=False, private=True)
    return path
