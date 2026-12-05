"""Replay a recording into the store, and verify stored runs against their recordings."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from winad.capture.pipeline import Pipeline
from winad.capture.reference import reference_counts
from winad.cdp.recording import read_recording
from winad.cdp.replay import ReplayConnection
from winad.core.classifier import Classifier
from winad.storage.db import Store, StoreWriter

REPLAY_ENDED = "replay ended"


async def replay_recording(
    path: Path,
    db_path: Path,
    *,
    label: str | None = None,
    classifier: Classifier | None = None,
    ad_pages: tuple[str, ...] = (),
    profile: str = "replay",
) -> tuple[int, int, dict[str, Any]]:
    """Run a recording through the capture pipeline into the store. Returns (session, run, stats)."""
    messages = read_recording(path)
    if not messages:
        raise ValueError(f"{path} has no messages")
    writer = StoreWriter(db_path)
    await writer.start()
    session_id = await writer.call(
        "begin_session", profile, label or f"replay: {path.name}", messages[0].t
    )
    run_id = await writer.call(
        "begin_run", session_id, started_at=messages[0].t, record_path=str(path)
    )
    conn = ReplayConnection(messages)
    # No pipeline.start(): the recorded attach events drive the session manager.
    pipeline = Pipeline(
        conn,
        classifier or Classifier.load_default(),
        writer,
        run_id,
        clock=conn.clock,
        ad_pages=ad_pages,
    )
    await conn.run()
    await pipeline.finish(REPLAY_ENDED, connected=False)
    stats = pipeline.stats()
    end = messages[-1].t  # recorded time, so the session shows the recording's length
    await writer.call("end_run", run_id, REPLAY_ENDED, stats, ended_at=end)
    await writer.flush()
    await writer.call(
        "end_session", session_id, REPLAY_ENDED, {"runs": 1, "writer": writer.stats()}, end
    )
    await writer.close()
    return session_id, run_id, stats


@dataclass(frozen=True)
class Check:
    name: str
    expected: Any
    actual: Any

    @property
    def ok(self) -> bool:
        return self.expected == self.actual


def verify_run(store: Store, run_id: int, recording: Path) -> list[Check]:
    """Compare what the store holds for a run with naive counts from its raw recording."""
    ref = reference_counts(read_recording(recording))
    got = store.run_counts(run_id)
    return [
        Check("requests", ref["requests"], got["requests"]),
        Check("hops (incl. redirects)", ref["hops"], got["hops"]),
        Check("redirects", ref["redirects"], got["redirects"]),
        Check("finished", ref["finished"], got["finished"]),
        Check("failed", ref["failed"], got["failed"]),
        Check("still open at end", ref["open"], got["incomplete"]),
        Check("websockets", ref["websockets"], got["websockets"]),
        Check(
            "requests by target type",
            ref["requests_by_target_type"],
            got["requests_by_target_type"],
        ),
    ]
