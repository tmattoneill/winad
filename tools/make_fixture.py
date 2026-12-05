"""Cut a window from a CDP recording and redact it into a committable test fixture.

    uv run python tools/make_fixture.py <cdp.jsonl> tests/fixtures/<name>.redacted.jsonl.gz \
        --duration 60

Writes the fixture plus a check report. Read the report before committing: anything listed
under LEAK, email, public IP or Windows user path must be fixed in winad/cdp/redact.py first;
high-entropy strings are for review (most are harmless hashes of public things).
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

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(args.output, "wt", encoding="utf-8", compresslevel=9) as fh:
        for line in lines:
            fh.write(line + "\n")

    size_kb = args.output.stat().st_size / 1024
    print(f"Wrote {args.output} ({len(lines)} messages, {size_kb:.0f} KB)")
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
        return 2
    if size_kb > 1024:
        print("\nFixture is over 1 MB: use a shorter --duration.")
        return 3
    return 0


def _structural(m: RecordedMessage) -> bool:
    return m.dir == "out" or "id" in m.msg or (m.method or "").startswith("Target.")


if __name__ == "__main__":
    sys.exit(main())
