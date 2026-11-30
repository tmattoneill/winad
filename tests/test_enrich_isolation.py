"""Enrichment stays optional: nothing else imports it, and it changes no other output (E1).

Rule 1 of project/enrichment.md: capture, analysis, checks, HAR and the report never load
`winad.enrich`. The exceptions are `winad.cli.main`, lazily, inside the enrich command, and the
Admin panel's API routes (`winad.api.routes.admin`), lazily, inside the enrichment handlers.
"""

from __future__ import annotations

import ast
import asyncio
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from winad.analysis.run import analyse_session
from winad.capture.offline import replay_recording
from winad.cli.main import app
from winad.storage.db import Store

SRC = Path(__file__).resolve().parents[1] / "src" / "winad"
STARTUP = Path(__file__).parent / "fixtures" / "medal-startup-45s.redacted.jsonl.gz"


def _is_enrich_import(node: ast.AST) -> bool:
    if isinstance(node, ast.ImportFrom):
        return (node.module or "").startswith("winad.enrich")
    if isinstance(node, ast.Import):
        return any(a.name.startswith("winad.enrich") for a in node.names)
    return False


def _enrich_imports(tree: ast.AST) -> list[ast.AST]:
    return [n for n in ast.walk(tree) if _is_enrich_import(n)]


def _module_level_enrich_imports(tree: ast.AST) -> list[ast.AST]:
    """Enrich imports that run when the module loads: anywhere not inside a function body."""
    found: list[ast.AST] = []
    stack = list(ast.iter_child_nodes(tree))
    while stack:
        node = stack.pop()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            continue
        if _is_enrich_import(node):
            found.append(node)
        stack.extend(ast.iter_child_nodes(node))
    return found


LAZY_IMPORTERS = {"cli/main.py", "api/routes/admin.py"}


def test_only_the_cli_imports_enrich_and_only_inside_a_function() -> None:
    importers = {}
    for path in SRC.rglob("*.py"):
        rel = path.relative_to(SRC).as_posix()
        if rel.startswith("enrich/"):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if _enrich_imports(tree):
            importers[rel] = tree
    assert set(importers) <= LAZY_IMPORTERS, f"unexpected importers: {sorted(importers)}"
    for rel, tree in importers.items():
        assert not _module_level_enrich_imports(tree), (
            f"{rel} must import winad.enrich lazily, inside the function that needs it"
        )


def test_loading_the_api_does_not_load_enrich() -> None:
    code = (
        "import sys\n"
        "import winad.api.app\n"
        "print(sorted(m for m in sys.modules if m.startswith('winad.enrich')))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, env=_env(), timeout=120
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "[]"


def test_loading_the_cli_and_running_a_command_does_not_load_enrich(tmp_path: Path) -> None:
    code = (
        "import sys\n"
        "from typer.testing import CliRunner\n"
        "from winad.cli.main import app\n"
        "out = CliRunner().invoke(app, ['sessions'])\n"
        "assert out.exit_code == 0, out.output\n"
        "loaded = sorted(m for m in sys.modules if m.startswith('winad.enrich'))\n"
        "print(loaded)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env={**_env(), "WINAD_HOME": str(tmp_path)},
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "[]"


def _env() -> dict[str, str]:
    import os

    return dict(os.environ)


@pytest.mark.skipif(not STARTUP.exists(), reason="fixture not generated")
def test_existing_commands_are_byte_identical_with_enrichment_present(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("WINAD_HOME", str(tmp_path))
    db = tmp_path / "winad.db"
    session_id, _, _ = asyncio.run(replay_recording(STARTUP, db))
    store = Store(db)
    analyse_session(store, session_id)
    store.close()
    commands = [
        ["sessions"],
        ["check"],
        ["check", "--json"],
        ["check", "video"],
        ["check", "ids"],
        ["requests", "--limit", "50"],
    ]

    def run_all() -> list[str]:
        outputs = []
        for cmd in commands:
            out = CliRunner().invoke(app, [*cmd, "--db", str(db)])
            assert out.exit_code == 0, (cmd, out.output)
            outputs.append(out.output)
        return outputs

    before = run_all()
    (tmp_path / "enrichment.yaml").write_text(
        "sources:\n  wrapper: {type: file, path: w.csv}\n", encoding="utf-8"
    )
    (tmp_path / "w.csv").write_text(
        "window_start,window_end,metric,value\na,b,requests,1\n", encoding="utf-8"
    )
    assert CliRunner().invoke(app, ["enrich"]).exit_code == 0
    assert (tmp_path / "enrichment.db").exists()
    assert run_all() == before
