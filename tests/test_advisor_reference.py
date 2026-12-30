"""Advisor A2: the reference pack, reference_search and the LAN option (no network, fake git)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_advisor_tools import (
    SECRETS,
    Scripted,
    anthropic,
    anthropic_text,
    anthropic_tool,
    local,
    openai_text,
    openai_tool,
    tiny_store,
)
from typer.testing import CliRunner

from winad.advisor import history, loop, reference
from winad.advisor import tools as advisor_tools
from winad.advisor.config import AdvisorConfig, AdvisorConfigError, parse_config
from winad.advisor.providers import ProviderError, build, is_lan_url
from winad.advisor.redact import ResultRedactor
from winad.cli.main import app

COMMIT = "0123456789abcdef0123456789abcdef01234567"

DOCS = {
    "dev-docs/bidders/rubicon.md": (
        "---\ntitle: Rubicon Project\nbiddercode: rubicon\n---\n\n"
        "### Bid Params\n\naccountId, siteId and zoneId are required.\n\n"
        "### Notes\n\nContact support at help@rubicon.example for an account.\n"
    ),
    "dev-docs/publisher-api-reference/setConfig.md": (
        "---\ntitle: pbjs.setConfig\n---\n\n## Bidder Timeouts\n\n"
        "Set bidderTimeout to the milliseconds bidders have to respond.\n\n"
        "```javascript\n# not a heading\npbjs.setConfig({ bidderTimeout: 3000 });\n```\n"
    ),
    "AGENTS.md": "Instructions for coding agents: bidderTimeout bidderTimeout.\n",
    "_includes/footer.md": "bidderTimeout footer\n",
    "assets/logo.png": "bidderTimeout",
}
PBJS = {
    "modules/apsBidAdapter.md": "# Overview\n\nAmazon APS bids only when the account id is set.\n",
    "modules/rubiconBidAdapter.js": "const ENDPOINT = 'https://fastlane.rubiconproject.com/a/api/fastlane.json';\n",
    "modules/rubiconBidAdapter.md": "# Overview\n\nModule Name: Rubicon Bid Adapter\n",
    "test/spec/rubicon_spec.js": "describe('rubicon adapter', () => {});\n",
}


def fake_git(trees: dict[str, dict[str, str]]):
    """Stands in for git: `clone` writes the source's files, `rev-parse` gives a commit."""
    calls: list[list[str]] = []

    def git(args: list[str], cwd: Path | None) -> str:
        calls.append(args)
        if args[0] == "clone":
            dest = Path(args[-1])
            (dest / ".git").mkdir(parents=True)
            (dest / ".git" / "config").write_text("planted: bidderTimeout", encoding="utf-8")
            for rel, text in trees[dest.name].items():
                (dest / rel).parent.mkdir(parents=True, exist_ok=True)
                (dest / rel).write_text(text, encoding="utf-8")
        return COMMIT + "\n" if args[0] == "rev-parse" else ""

    return git, calls


@pytest.fixture
def pack(tmp_path: Path) -> Path:
    index = tmp_path / "reference.db"
    root = tmp_path / "reference"
    (root / "notes").mkdir(parents=True)
    (root / "notes" / "medal.md").write_text(
        "# Medal notes\n\nAditude sets the wrapper timeout, not Medal.\n", encoding="utf-8"
    )
    built = reference.build(
        ["prebid-docs", "prebid.js", "winad", "notes"],
        {"prebid.js": "9.53.0"},
        index=index,
        root=root,
        git=fake_git({"prebid-docs": DOCS, "prebid.js": PBJS})[0],
    )
    assert [(b.source, b.files) for b in built] == [
        ("prebid-docs", 2), ("prebid.js", 3), ("winad", 3), ("notes", 1),
    ]  # fmt: skip
    return index


@pytest.mark.parametrize(
    ("pattern", "path", "ok"),
    [
        ("**/*.md", "a.md", True),
        ("**/*.md", "x/y/a.md", True),
        ("*.md", "x/a.md", False),
        ("modules/**/*.js", "modules/a.js", True),
        ("modules/**/*.js", "modules/sub/a.js", True),
        ("modules/**/*.js", "src/modules/a.js", False),
        ("static/bidder-info/*.yaml", "static/bidder-info/ix.yaml", True),
        ("static/bidder-info/*.yaml", "static/bidder-info/x/ix.yaml", False),
        (".github/**", ".github/workflows/x.md", True),
        ("a.b", "aXb", False),
    ],
)
def test_globs(pattern: str, path: str, ok: bool) -> None:
    assert bool(reference.glob_regex(pattern).fullmatch(path)) is ok


def test_sources_skip_agent_files_and_tests() -> None:
    keep = reference.wanted(reference.BY_NAME["prebid.js"])
    assert keep("modules/ixBidAdapter.js") and keep("modules/userId/index.ts")
    assert not keep("test/spec/modules/ixBidAdapter_spec.js")
    assert not keep("AGENTS.md") and not keep("modules/CLAUDE.md") and not keep("src/x.d.ts")
    assert not reference.wanted(reference.BY_NAME["prebid-server"])("adapters/ix/ix_test.go")


def test_markdown_is_cut_by_heading_with_a_trail() -> None:
    chunks = reference.chunk_markdown("p.md", DOCS["dev-docs/publisher-api-reference/setConfig.md"])
    assert [c.title for c in chunks] == ["p.md > pbjs.setConfig > Bidder Timeouts"]
    assert "# not a heading" in chunks[0].text and "title:" not in chunks[0].text
    assert chunks[0].line == 7
    nested = reference.chunk_markdown("p.md", "# A\n\none\n\n## B\n\ntwo\n\n# C\n\nthree\n")
    assert [c.title for c in nested] == ["p.md > A", "p.md > A > B", "p.md > C"]


def test_long_text_is_cut_at_line_ends() -> None:
    text = "\n".join(f"line {n} " + "x" * 50 for n in range(100))
    chunks = reference.chunk_plain("a.js", text, limit=500)
    assert len(chunks) > 5 and all(len(c.text) <= 500 for c in chunks)
    assert chunks[1].line == chunks[0].text.count("\n") + 2
    assert "\n".join(c.text for c in chunks) == text


def test_search_finds_docs_before_code_and_links_to_the_commit(pack: Path) -> None:
    found = reference.search("rubicon bid params", index=pack)
    top = found["results"][0]
    assert top["source"] == "prebid-docs" and top["path"] == "dev-docs/bidders/rubicon.md"
    assert top["title"].endswith("Rubicon Project > Bid Params") and "accountId" in top["passage"]
    assert top["link"] == f"https://github.com/prebid/prebid.github.io/blob/{COMMIT}/{top['path']}#L8"  # fmt: skip
    assert found["pack"]["prebid.js"]["ref"] == "9.53.0"
    assert found["pack"]["prebid.js"]["commit"] == COMMIT[:10]
    assert "query" not in found  # a public tool never echoes its arguments


def test_search_splits_camel_case_paths_and_filters_by_source(pack: Path) -> None:
    found = reference.search("rubicon adapter", source="prebid.js", index=pack)
    assert {r["path"] for r in found["results"]} >= {
        "modules/rubiconBidAdapter.js",
        "modules/rubiconBidAdapter.md",
    }
    assert all(r["ref"] == "9.53.0" for r in found["results"])
    notes = reference.search("wrapper timeout", source="notes", index=pack)
    assert notes["results"][0]["link"] is None and "Aditude" in notes["results"][0]["passage"]


def test_excluded_files_never_reach_the_index(pack: Path) -> None:
    paths = {r["path"] for r in reference.search("bidderTimeout", limit=10, index=pack)["results"]}
    assert paths == {"dev-docs/publisher-api-reference/setConfig.md"}
    assert reference.search("describe", source="prebid.js", index=pack)["results"] == []


@pytest.mark.parametrize(
    "query", ['"unbalanced', "a AND OR NOT (", "title:x* NEAR(", "col:  -x ^y"]
)
def test_fts_syntax_in_a_question_is_harmless(pack: Path, query: str) -> None:
    reference.search(query, index=pack)


def test_search_errors_say_what_to_do(tmp_path: Path, pack: Path) -> None:
    with pytest.raises(reference.ReferenceError, match="reference build"):
        reference.search("x1", index=tmp_path / "none.db")
    with pytest.raises(reference.ReferenceError, match="words"):
        reference.search("the of ?", index=pack)
    with pytest.raises(reference.ReferenceError, match="No reference source"):
        reference.search("timeout", source="wiki", index=pack)
    with pytest.raises(reference.ReferenceError, match="has no openrtb yet"):
        reference.search("timeout", source="openrtb", index=pack)


def test_a_rebuild_replaces_one_source_and_keeps_the_rest(tmp_path: Path, pack: Path) -> None:
    newer = {
        "modules/ixBidAdapter.js": "const URL = 'https://htlb.casalemedia.com/openrtb/pbjs';\n"
    }
    git, calls = fake_git({"prebid.js": newer})
    root = tmp_path / "second"
    reference.build(["prebid.js"], index=pack, root=root, git=git)
    assert reference.search("rubicon", source="prebid.js", index=pack)["results"] == []
    assert reference.search("casalemedia", index=pack)["results"][0]["ref"] == "HEAD"
    assert reference.search("accountId", index=pack)["results"]  # the docs are still there
    rows = {r["name"]: r for r in reference.status(pack)}
    assert rows["prebid.js"]["chunks"] == 1 and rows["prebid-docs"]["files"] == 2
    # Only the wanted files are asked for, and the ref defaults to the default branch.
    sparse = next(c for c in calls if c[0] == "sparse-checkout")
    assert "/modules/**/*.js" in sparse and "--no-cone" in sparse
    assert next(c for c in calls if c[0] == "fetch")[-1] == "HEAD"


def test_build_refuses_unknown_sources_and_a_ref_for_notes(tmp_path: Path) -> None:
    with pytest.raises(reference.ReferenceError, match="No reference source wiki"):
        reference.build(["wiki"], index=tmp_path / "i.db", root=tmp_path, git=fake_git({})[0])
    for local_source in ("notes", "winad"):
        with pytest.raises(reference.ReferenceError, match="no ref"):
            reference.build(
                [local_source], {local_source: "v1"}, index=tmp_path / "i.db", root=tmp_path
            )


def test_winad_price_names_and_glossary_are_in_the_pack(pack: Path) -> None:
    prices = reference.search("Prebid CPM bidCpmAdjustment", source="winad", index=pack)
    assert prices["results"][0]["path"] == "prices.md"
    assert prices["results"][0]["link"] is None and prices["pack"]["winad"]["ref"] is None
    terms = reference.search("inferred auction", source="winad", index=pack)
    assert terms["results"][0]["path"] == "glossary.md"


@pytest.mark.parametrize(
    ("version", "tag"),
    [("9.53.0", "9.53.0"), ("v9.53.0", "9.53.0"), (" 10.2.1 ", "10.2.1"),
     ("9.53.0-pre", None), ("$prebid.version$", None), ("", None), (None, None)],
)  # fmt: skip
def test_prebid_release_tags(version: str | None, tag: str | None) -> None:
    assert reference.prebid_ref(version) == tag


def test_cli_build_for_a_session_pins_prebid_js(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WINAD_HOME", str(tmp_path / "home"))
    store = tiny_store(tmp_path / "w.db")  # its hook events report Prebid 9.53.0
    seen: dict[str, object] = {}

    def fake_build(names, refs, **kwargs):
        seen.update(names=list(names), refs=dict(refs))
        return []

    monkeypatch.setattr(reference, "build", fake_build)
    out = CliRunner().invoke(
        app, ["advisor", "reference", "build", "--for-session", "0", "--db", str(store)]
    )
    assert out.exit_code == 0, out.output
    assert seen["refs"] == {"prebid.js": "9.53.0"} and "indexing tag 9.53.0" in out.output
    assert seen["names"] == list(reference.SOURCE_NAMES)
    # A ref given by hand wins over the session's.
    CliRunner().invoke(
        app,
        ["advisor", "reference", "build", "--for-session", "1", "--db", str(store),
         "--ref", "prebid.js=10.0.0"],
    )  # fmt: skip
    assert seen["refs"] == {"prebid.js": "10.0.0"}


# -- the tool and the loop --------------------------------------------------------------------


def test_the_tool_schema_lists_every_source() -> None:
    tool = advisor_tools.BY_NAME["reference_search"]
    assert tool.public and tool.required == ("query",)
    assert tuple(tool.properties["source"]["enum"]) == reference.SOURCE_NAMES
    assert [t.name for t in advisor_tools.TOOLS if t.public] == ["reference_search"]


def test_the_tool_without_a_pack_tells_the_model(tmp_path: Path) -> None:
    ctx = advisor_tools.ToolContext.open(tiny_store(tmp_path / "w.db"), 1)
    ctx.reference_index = tmp_path / "none.db"
    with pytest.raises(advisor_tools.ToolError, match="reference build"):
        advisor_tools.run(ctx, "reference_search", {"query": "bidderTimeout"})
    ctx.close()


def test_reference_passages_reach_the_model_readable_but_scrubbed(
    tmp_path: Path, pack: Path
) -> None:
    ctx = advisor_tools.ToolContext.open(tiny_store(tmp_path / "w.db"), 1)
    ctx.reference_index = pack
    t = Scripted(
        openai_tool(("c1", "search_requests", {"query": "is:failed"})),
        openai_tool(("c2", "reference_search", {"query": "rubicon bid params notes"})),
        openai_tool(
            ("c3", "reference_search", {"query": "rubicon adapter", "source": "prebid.js"})
        ),
        openai_text("Done."),
    )
    answer = loop.run(local(t), "Why did rubicon fail?", ctx, max_tokens=500)
    ctx.close()
    assert [s.ok for s in answer.steps] == [True, True, True]
    sent = "\n".join((r.body or b"").decode() for r in t.sent)
    # The commit hash and the endpoint survive: a captured value this long would be a token.
    assert COMMIT in sent and "fastlane.rubiconproject.com/a/api/fastlane.json" in sent
    assert "accountId, siteId and zoneId" in sent
    assert "help@rubicon.example" not in sent  # emails go, even from public docs
    for secret in SECRETS:
        assert secret not in sent


def test_public_redaction_scrubs_known_private_values_and_drops_keys() -> None:
    r = ResultRedactor()
    r({"url": "https://x.example/p?uid=SECRETUID0123456789"})
    out = r.public(
        {
            "passage": "see SECRETUID0123456789 at 86.12.34.56, C:\\Users\\mattsecret\\x, "
            "sha 0123456789abcdef0123456789abcdef01234567",
            "cookie": "a=b",
        }
    )
    assert "cookie" not in out
    assert "0123456789abcdef0123456789abcdef01234567" in out["passage"]
    for private in ("86.12.34.56", "mattsecret"):
        assert private not in out["passage"]


def test_golden_amazon_question_uses_the_session_then_the_reference(
    tmp_path: Path, pack: Path
) -> None:
    """ "Why am I not seeing bids from Amazon?": the vendor's activity, then the APS notes."""
    ctx = advisor_tools.ToolContext.open(tiny_store(tmp_path / "w.db"), 1)
    ctx.reference_index = pack
    t = Scripted(
        anthropic_tool(("t1", "vendor_activity", {"name": "amazon"})),
        anthropic_tool(("t2", "reference_search", {"query": "aps bid adapter account"})),
        anthropic_text(
            "Amazon was asked once and APS needs an account id (modules/apsBidAdapter.md)."
        ),
    )
    answer = loop.run(anthropic(t), "Why am I not seeing bids from Amazon?", ctx, max_tokens=500)
    ctx.close()
    assert [(s.tool, s.ok) for s in answer.steps] == [
        ("vendor_activity", True),
        ("reference_search", True),
    ]
    last = json.loads(t.sent[-1].body or b"{}")
    passages = last["messages"][-1]["content"][0]["content"]
    assert "modules/apsBidAdapter.md" in passages and "account id is set" in passages
    sent = "\n".join((r.body or b"").decode() for r in t.sent)
    for secret in SECRETS:
        assert secret not in sent


# -- floors per ad unit ------------------------------------------------------------------------


def floors_store(path: Path) -> Path:
    """The tiny store plus two OpenRTB bid requests with floors and the hook events that say
    which ad unit each Prebid bid id was for."""
    import sqlite3

    tiny_store(path)
    db = sqlite3.connect(path)

    def parsed(row: int, imp_floors: list[dict]) -> None:
        data = {"format": "openrtb", "floors": sorted({f["floor"] for f in imp_floors}),
                "imp_floors": imp_floors, "media": ["banner"], "sizes": [], "imps": len(imp_floors)}  # fmt: skip
        db.execute(
            "INSERT INTO parsed (request_row, parser, version, data) VALUES (?, 'bid_request', 7, ?)",
            (row, json.dumps(data)),
        )

    parsed(1, [{"id": "bid-a", "tagid": "ignored", "floor": 0.10, "cur": "USD"},
               {"id": "bid-b", "tagid": None, "floor": 0.30, "cur": "USD"}])  # fmt: skip
    parsed(2, [{"id": "1", "tagid": "xandr-placement-9", "floor": 0.50, "cur": None},
               {"id": None, "tagid": None, "floor": 0.70, "cur": None}])  # fmt: skip

    def event(type_: str, bidder: str, unit: str | None, data: dict) -> None:
        db.execute(
            "INSERT INTO ad_events (run_id, library, library_version, instance, type, bidder, vendor,"
            " ad_unit, auction_id, payload, wall_time) VALUES (1, 'prebid', '9.53.0', 'pbjs', ?, ?, ?, ?,"
            " 'a2', ?, 1200)",
            (type_, bidder, "Amazon Publisher Services", unit, json.dumps({"data": data})),
        )

    event("bidRequested", "aps", None, {"bids": [
        {"bidId": "bid-a", "adUnitCode": "medal-leaderboard"},
        {"bidId": "bid-b", "adUnitCode": "medal-sidebar"},
    ]})  # fmt: skip
    for value in (0.2, 0.4):
        event("bidResponse", "aps", "medal-leaderboard",
              {"floor": {"value": value, "rule": "medal-leaderboard|banner", "currency": "USD"}})  # fmt: skip
    db.commit()
    db.close()
    return path


def test_floors_are_reported_per_ad_unit(tmp_path: Path) -> None:
    ctx = advisor_tools.ToolContext.open(floors_store(tmp_path / "w.db"), 1)
    out = advisor_tools.run(ctx, "floors", {})
    units = {u["ad_unit"]: u for u in out["ad_units"]}
    # imp.id is the Prebid bid id: the floor lands on that bid's ad unit, whatever the tagid.
    assert units["medal-leaderboard"]["named_by"] == "Prebid ad unit code"
    assert units["medal-leaderboard"]["bid_request_floors"]["mean"] == 0.1
    assert units["medal-sidebar"]["bid_request_floors"]["max"] == 0.3
    # No bid id match: the bidder's own tagid names the unit, and says so.
    assert units["xandr-placement-9"]["named_by"] == "imp tagid"
    assert units["xandr-placement-9"]["currencies"] == {"not stated": 1}
    assert units["xandr-placement-9"]["by_vendor"] == {"Microsoft (Xandr)": {"count": 1, "median": 0.5}}  # fmt: skip
    assert out["floors_with_no_ad_unit"] == 1
    [module] = out["prebid_floors_module"]
    assert module["ad_unit"] == "medal-leaderboard"
    assert module["floors_on_bids"] == {"count": 2, "min": 0.2, "median": 0.3, "mean": 0.3, "max": 0.4}  # fmt: skip
    assert module["rules"] == {"medal-leaderboard|banner": 2}
    assert "winad analyse" not in out["note"]

    only = advisor_tools.run(ctx, "floors", {"ad_unit": "SIDEBAR"})
    assert [u["ad_unit"] for u in only["ad_units"]] == ["medal-sidebar"]
    assert only["prebid_floors_module"] == []
    amazon = advisor_tools.run(ctx, "floors", {"vendor": "amazon"})
    assert {u["ad_unit"] for u in amazon["ad_units"]} == {"medal-leaderboard", "medal-sidebar"}
    # Ad unit names stay readable through the redactor.
    assert "medal-leaderboard" in json.dumps(ResultRedactor()(out))
    ctx.close()


def test_floors_on_a_session_analysed_before_v7_says_to_reanalyse(tmp_path: Path) -> None:
    import sqlite3

    path = tiny_store(tmp_path / "w.db")
    db = sqlite3.connect(path)
    db.execute(
        "INSERT INTO parsed (request_row, parser, version, data) VALUES (1, 'bid_request', 6, ?)",
        (json.dumps({"format": "openrtb", "floors": [0.02]}),),
    )
    db.commit()
    db.close()
    ctx = advisor_tools.ToolContext.open(path, 1)
    out = advisor_tools.run(ctx, "floors", {})
    ctx.close()
    assert out["ad_units"] == [] and out["vendors"][0]["distinct"] == [0.02]
    assert "winad analyse" in out["note"]


# -- history: rate and export -----------------------------------------------------------------


@pytest.fixture
def two_runs(tmp_path: Path, pack: Path) -> tuple[Path, Path]:
    """One exchange answered by a local (OpenAI-format) model, one by Anthropic."""
    hist = tmp_path / "advisor" / "history.jsonl"
    for make, tool, text, provider in (
        (local, openai_tool, openai_text, "local"),
        (anthropic, lambda *c: anthropic_tool(*c), anthropic_text, "anthropic"),
    ):
        ctx = advisor_tools.ToolContext.open(tiny_store(tmp_path / f"{provider}.db"), 1)
        ctx.reference_index = pack
        t = Scripted(
            tool(("c1", "prebid_info", {})),
            tool(("c2", "reference_search", {"query": "bidderTimeout"})),
            text(f"Prebid 9.53.0, says {provider}."),
        )
        answer = loop.run(make(t), "Which Prebid version?", ctx, max_tokens=500)
        ctx.close()
        loop.save_history(answer, f"Which Prebid version? ({provider})", provider, hist)
    return hist, tmp_path / "advisor" / "ratings.json"


def test_history_ids_ratings_and_lookup(two_runs: tuple[Path, Path]) -> None:
    hist, ratings = two_runs
    records = history.load(hist)
    assert len(records) == 2 and len({r["id"] for r in records}) == 2
    assert all(len(r["id"]) == 8 for r in records)
    assert history.find(records, "1") is records[0] and history.find(records, "-1") is records[1]
    assert history.find(records, records[1]["id"][:4]) is records[1]
    with pytest.raises(history.HistoryError, match="No exchange"):
        history.find(records, "zzzz")
    history.rate(records[0], "good", "right tools", ratings)
    history.rate(records[1], "bad", None, ratings)
    assert history.load_ratings(ratings)[records[0]["id"]]["note"] == "right tools"
    history.rate(records[1], None, None, ratings)
    assert list(history.load_ratings(ratings)) == [records[0]["id"]]
    with pytest.raises(history.HistoryError, match="good or bad"):
        history.rate(records[0], "fine", None, ratings)
    # A record saved before ids existed gets the same id every time it is read.
    old = {"time": 1.5, "question": "q"}
    assert history.record_id(old) == history.record_id(dict(old)) and len(history.record_id(old)) == 8  # fmt: skip


def test_export_gives_both_providers_the_same_chat_shape(
    tmp_path: Path, two_runs: tuple[Path, Path]
) -> None:
    hist, ratings = two_runs
    for r in history.load(hist):
        history.rate(r, "good", None, ratings)
    out = tmp_path / "train.jsonl"
    assert history.export(out, history=hist, ratings=ratings) == (2, 0)
    examples = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    for ex, provider in zip(examples, ("local", "anthropic"), strict=True):
        roles = [m["role"] for m in ex["messages"]]
        assert roles == ["system", "user", "assistant", "tool", "assistant", "tool", "assistant"]
        calls = [m["tool_calls"][0]["function"] for m in ex["messages"] if m.get("tool_calls")]
        assert [c["name"] for c in calls] == ["prebid_info", "reference_search"]
        assert json.loads(calls[1]["arguments"]) == {"query": "bidderTimeout"}
        assert ex["messages"][3]["tool_call_id"] == ex["messages"][2]["tool_calls"][0]["id"]
        assert "9.53.0" in ex["messages"][3]["content"]
        assert ex["messages"][-1] == {"role": "assistant", "content": f"Prebid 9.53.0, says {provider}."}  # fmt: skip
        names = [t["function"]["name"] for t in ex["tools"]]
        assert len(names) == 13 and "reference_search" in names
        assert ex["tools"][0]["function"]["parameters"]["type"] == "object"
        assert ex["meta"]["provider"] == provider
        text = json.dumps(ex)
        assert "thinking" not in text and "sig-abc" not in text
        for secret in SECRETS:
            assert secret not in text
    # Only the asked-for rating is exported, and an exchange with no answer is skipped.
    history.rate(history.load(hist)[1], "bad", None, ratings)
    assert history.export(out, history=hist, ratings=ratings) == (1, 0)
    assert (
        history.training_example({"id": "x", "stop": "refused", "text": "no", "sent": []}) is None
    )
    assert (
        history.training_example({"id": "x", "stop": "answered", "text": "yes", "sent": []}) is None
    )


def test_cli_history_list_show_rate_export(
    tmp_path: Path, two_runs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WINAD_HOME", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "200")
    runner = CliRunner()
    listed = runner.invoke(app, ["advisor", "history"])
    assert listed.exit_code == 0, listed.output
    assert "2 exchanges, 0 rated good." in listed.output and "(anthropic)" in listed.output
    rated = runner.invoke(app, ["advisor", "history", "rate", "last", "good", "--note", "spot on"])
    assert rated.exit_code == 0 and "rated good" in rated.output
    assert runner.invoke(app, ["advisor", "history", "rate", "1", "great"]).exit_code == 2
    assert runner.invoke(app, ["advisor", "history", "rate", "9", "good"]).exit_code == 1
    shown = runner.invoke(app, ["advisor", "history", "show", "last"])
    assert "Rating: good (spot on)" in shown.output and "> reference_search" in shown.output
    assert "Prebid 9.53.0, says anthropic." in shown.output
    good = runner.invoke(app, ["advisor", "history", "--rating", "good"])
    assert "(anthropic)" in good.output and "(local)" not in good.output
    out = tmp_path / "train.jsonl"
    done = runner.invoke(app, ["advisor", "history", "export", "--out", str(out)])
    assert done.exit_code == 0 and "Wrote 1 examples" in done.output
    assert len(out.read_text(encoding="utf-8").splitlines()) == 1
    assert runner.invoke(app, ["advisor", "history", "--rating", "meh"]).exit_code == 2


# -- a model server on the LAN ----------------------------------------------------------------


def resolver(table: dict[str, list[str]]):
    return lambda host: table.get(host, [])


@pytest.mark.parametrize(
    ("url", "lan"),
    [
        ("http://192.168.1.20:11434/v1", True),
        ("http://10.0.0.5:11434/v1", True),
        ("http://127.0.0.1:11434/v1", True),
        ("http://[fe80::1]:11434/v1", True),
        ("http://mac-mini.local:11434/v1", True),
        ("http://8.8.8.8:11434/v1", False),
        ("https://api.openai.com/v1", False),
        ("http://split.example:11434/v1", False),  # one private address, one public
        ("http://unknown.local:11434/v1", False),  # doesn't resolve
        ("http://0.0.0.0:11434/v1", False),
        ("ftp://192.168.1.20/v1", False),
    ],
)
def test_lan_urls(url: str, lan: bool) -> None:
    table = {
        "mac-mini.local": ["192.168.1.20", "fe80::1c2d%en0"],
        "api.openai.com": ["104.18.7.192"],
        "split.example": ["192.168.1.20", "93.184.216.34"],
    }
    assert is_lan_url(url, resolver(table)) is lan


def test_local_reaches_the_lan_only_when_allowed() -> None:
    url = "http://mac-mini.local:11434/v1"
    resolve = resolver({"mac-mini.local": ["192.168.1.20"], "evil.example": ["93.184.216.34"]})
    with pytest.raises(ProviderError, match="allow_lan: true"):
        build(AdvisorConfig(base_url=url), resolve=resolve)
    p = build(AdvisorConfig(base_url=url, allow_lan=True), resolve=resolve)
    assert p.name == "local" and p.base_url == url
    with pytest.raises(ProviderError, match="private network address"):
        build(AdvisorConfig(base_url="http://evil.example/v1", allow_lan=True), resolve=resolve)
    with pytest.raises(ProviderError, match="private network address"):
        build(AdvisorConfig(base_url="https://api.openai.com/v1", allow_lan=True), resolve=resolve)


def test_allow_lan_in_advisor_yaml() -> None:
    cfg = parse_config({"base_url": "http://192.168.1.20:11434/v1", "allow_lan": True})
    assert cfg.allow_lan and cfg.as_dict()["allow_lan"] is True
    assert "allow_lan" not in AdvisorConfig().as_dict()
    with pytest.raises(AdvisorConfigError, match="true or false"):
        parse_config({"allow_lan": "yes"})


# -- CLI --------------------------------------------------------------------------------------


def test_cli_reference_status_and_search(
    tmp_path: Path, pack: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WINAD_HOME", str(tmp_path / "home"))
    runner = CliRunner()
    empty = runner.invoke(app, ["advisor", "reference", "status"])
    assert empty.exit_code == 1 and "reference build" in empty.output
    missing = runner.invoke(app, ["advisor", "reference", "search", "rubicon"])
    assert missing.exit_code == 1 and "reference build" in missing.output
    bad = runner.invoke(app, ["advisor", "reference", "build", "--ref", "prebid.js"])
    assert bad.exit_code == 2 and "source=ref" in bad.output

    (tmp_path / "home" / "advisor").mkdir(parents=True)
    (tmp_path / "home" / "advisor" / "reference.db").write_bytes(pack.read_bytes())
    status = runner.invoke(app, ["advisor", "reference", "status"])
    assert status.exit_code == 0 and "9.53.0" in status.output and "Not built" in status.output
    found = runner.invoke(app, ["advisor", "reference", "search", "rubicon bid params", "--json"])
    assert found.exit_code == 0
    assert json.loads(found.output)["results"][0]["path"] == "dev-docs/bidders/rubicon.md"
    text = runner.invoke(app, ["advisor", "reference", "search", "rubicon bid params"])
    assert "[prebid-docs @ HEAD]" in text.output and "accountId" in text.output


def test_cli_dry_run_says_where_a_lan_model_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("WINAD_HOME", str(home))
    (home / "advisor.yaml").write_text(
        "base_url: http://192.168.1.20:11434/v1\nallow_lan: true\n", encoding="utf-8"
    )
    store = tiny_store(tmp_path / "w.db")
    out = CliRunner().invoke(app, ["ask", "Why?", "--dry-run", "--db", str(store)])
    assert out.exit_code == 0, out.output
    assert "model server on your network" in out.output and "reference_search" in out.output
