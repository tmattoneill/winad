"""Cut a window from a CDP recording and redact it into a committable test fixture.

    uv run python tools/make_fixture.py <cdp.jsonl> tests/fixtures/<name>.redacted.jsonl.gz \
        --duration 60

Writes the fixture plus a check report, but only when the check finds nothing blocking and the
fixture is small enough. A failed run (exit 2 or 3) writes no file, so nothing leaky waits in
`tests/fixtures/` for `git add`. Read the report before committing: anything listed under LEAK,
email, public IP, IPv6 address, user path or coordinates must be fixed in winad/cdp/redact.py
first; high-entropy strings are for review (most are harmless hashes of public things).
"""

from __future__ import annotations

import argparse
import gzip
import json
import sys
from pathlib import Path

from winad.capture.reference import reference_counts
from winad.cdp.recording import RecordedMessage, read_recording
from winad.cdp.redact import Redactor, check_lines

MAX_FIXTURE_KB = 1024


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("recording", type=Path)
    parser.add_argument("output", type=Path, help="ends in .jsonl.gz")
    parser.add_argument("--start", type=float, default=0.0, help="seconds after the first message")
    parser.add_argument("--duration", type=float, default=60.0, help="seconds to keep")
    args = parser.parse_args(argv)

    messages = read_recording(args.recording)
    if not messages:
        print("Recording is empty.", file=sys.stderr)
        return 1
    t0 = messages[0].t
    window = [m for m in messages if args.start <= m.t - t0 <= args.start + args.duration]
    if args.start > 0:
        # Keep target attaches and command traffic from before the window so sessions in
        # it are known; drop everything else that came earlier.
        before = [m for m in messages if m.t - t0 < args.start and _structural(m)]
        window = before + window

    redactor = Redactor()
    redactor.learn_from([m.msg for m in window])
    lines = []
    for m in window:
        msg = redactor.message(m.msg)
        lines.append(
            json.dumps({"t": round(m.t, 6), "dir": m.dir, "msg": msg}, separators=(",", ":"))
        )

    # Compress in memory. The file only reaches disk after the checks below pass.
    packed = gzip.compress("".join(f"{line}\n" for line in lines).encode("utf-8"), compresslevel=9)
    size_kb = len(packed) / 1024
    print(f"Redacted {len(lines)} messages ({size_kb:.0f} KB compressed)")
    print(f"Learned personal values scrubbed everywhere: {len(redactor.known)}")
    print("Values tokenised by kind:", dict(redactor.counts.most_common()))
    redacted = [
        RecordedMessage(json.loads(x)["t"], json.loads(x)["dir"], json.loads(x)["msg"])
        for x in lines
    ]
    print("Reference counts:", json.dumps(reference_counts(redacted)))
    print()
    findings = check_lines(lines, redactor)
    blocking = [f for f in findings if not f.kind.startswith("high-entropy")]
    if not findings:
        print("Check: nothing suspicious found.")
    for f in findings:
        print(f"  {f.kind:34s} x{f.count:<5d} {f.preview:24s} {f.where}")
    if blocking:
        print(f"\n{len(blocking)} blocking finding(s): fix the redactor before committing.")
        print("Nothing was written.")
        return 2
    if size_kb > MAX_FIXTURE_KB:
        print(
            f"\nFixture is over {MAX_FIXTURE_KB} KB: use a shorter --duration. Nothing was written."
        )
        return 3

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(packed)
    print(f"\nWrote {args.output}")
    return 0


def _structural(m: RecordedMessage) -> bool:
    return m.dir == "out" or "id" in m.msg or (m.method or "").startswith("Target.")


if __name__ == "__main__":
    sys.exit(main())
