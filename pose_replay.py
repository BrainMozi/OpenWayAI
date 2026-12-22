#!/usr/bin/env python3
"""Pose log validation, summary and replay for OpenWayAI job A.

Input is UTF-8 JSONL: one JSON object per line. A file must contain exactly
one session (`session_id`, `source`), with strictly increasing `t_ns`
(session-relative clock in nanoseconds).

Commands:
    validate FILE   check the whole file against the record contract
    summarize FILE  print a JSON summary of the session
    replay FILE     re-emit the validated records in original order

`replay` performs no wall-clock timing and validates the complete file before
writing anything, so an invalid input never produces a partial replay.
`source: "synthetic"` marks simulated fixture data, not a real-device log.

Standard library only; Python 3.10+.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

SCHEMA_VERSION = "0.1"
FRAME = "arcore_session"
SOURCES = ("arcore", "synthetic")
TRACKING_STATES = ("TRACKING", "PAUSED", "STOPPED")
TRACKING = "TRACKING"
QUATERNION_TOLERANCE = 1e-3
MAX_ANDROID_TIMESTAMP = (1 << 63) - 1
MAX_ARCORE_COMPONENT = float.fromhex("0x1.fffffep127")
REQUIRED_FIELDS = (
    "schema_version",
    "session_id",
    "source",
    "frame",
    "t_ns",
    "tracking",
    "position_m",
    "orientation_xyzw",
)


class PoseLogError(ValueError):
    """Contract or parsing failure tied to a 1-based input line (if any)."""

    def __init__(self, message: str, line: Optional[int] = None):
        self.line = line
        self.message = message
        super().__init__(f"line {line}: {message}" if line is not None else message)


def _pairs_hook(pairs):
    obj: Dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate JSON key {key!r}")
        obj[key] = value
    return obj


def _reject_constant(token: str):
    raise ValueError(f"non-finite JSON constant {token!r} is not allowed")


def _find_non_finite(value: Any) -> bool:
    if isinstance(value, float):
        return not math.isfinite(value)
    if isinstance(value, dict):
        return any(_find_non_finite(v) for v in value.values())
    if isinstance(value, list):
        return any(_find_non_finite(v) for v in value)
    return False


def _is_finite_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and -MAX_ARCORE_COMPONENT <= value <= MAX_ARCORE_COMPONENT
    )


def _validate_vector(value: Any, length: int, name: str, line: int) -> None:
    if not isinstance(value, list) or len(value) != length:
        raise PoseLogError(
            f"{name} must be an array of {length} finite numbers", line
        )
    if not all(_is_finite_number(item) for item in value):
        raise PoseLogError(f"{name} must contain finite numbers in Android float range", line)


def _validate_quaternion(value: Any, line: int) -> None:
    _validate_vector(value, 4, "orientation_xyzw", line)
    norm = math.sqrt(sum(float(c) * float(c) for c in value))
    if abs(norm - 1.0) > QUATERNION_TOLERANCE:
        raise PoseLogError(
            "orientation_xyzw must be a unit quaternion within tolerance "
            f"{QUATERNION_TOLERANCE} (norm {norm:.6f})",
            line,
        )


def _validate_record(record: Any, line: int, ctx: Dict[str, Any]) -> None:
    if not isinstance(record, dict):
        raise PoseLogError("record must be a JSON object", line)
    for field in REQUIRED_FIELDS:
        if field not in record:
            raise PoseLogError(f"missing required field {field!r}", line)

    schema_version = record["schema_version"]
    if not isinstance(schema_version, str) or schema_version != SCHEMA_VERSION:
        raise PoseLogError(f"schema_version must be {SCHEMA_VERSION!r}", line)

    session_id = record["session_id"]
    if not isinstance(session_id, str) or session_id == "":
        raise PoseLogError("session_id must be a non-empty string", line)

    source = record["source"]
    if not isinstance(source, str) or source not in SOURCES:
        raise PoseLogError(f"source must be one of {list(SOURCES)}", line)

    frame = record["frame"]
    if not isinstance(frame, str) or frame != FRAME:
        raise PoseLogError(f"frame must be {FRAME!r}", line)

    t_ns = record["t_ns"]
    if not (isinstance(t_ns, int) and not isinstance(t_ns, bool)):
        raise PoseLogError("t_ns must be a JSON integer", line)
    if not 0 <= t_ns <= MAX_ANDROID_TIMESTAMP:
        raise PoseLogError("t_ns must be in the non-negative Android long range", line)

    tracking = record["tracking"]
    if not isinstance(tracking, str) or tracking not in TRACKING_STATES:
        raise PoseLogError(f"tracking must be one of {list(TRACKING_STATES)}", line)

    position = record["position_m"]
    orientation = record["orientation_xyzw"]
    if tracking == TRACKING:
        _validate_vector(position, 3, "position_m", line)
        _validate_quaternion(orientation, line)
    else:
        if position is not None:
            raise PoseLogError(
                f"position_m must be null when tracking is {tracking}", line
            )
        if orientation is not None:
            raise PoseLogError(
                f"orientation_xyzw must be null when tracking is {tracking}", line
            )

    if ctx["session_id"] is None:
        ctx["session_id"] = session_id
        ctx["session_line"] = line
    elif session_id != ctx["session_id"]:
        raise PoseLogError(
            f"session_id {session_id!r} differs from {ctx['session_id']!r} "
            f"first seen on line {ctx['session_line']}",
            line,
        )

    if ctx["source"] is None:
        ctx["source"] = source
        ctx["source_line"] = line
    elif source != ctx["source"]:
        raise PoseLogError(
            f"source {source!r} differs from {ctx['source']!r} "
            f"first seen on line {ctx['source_line']}",
            line,
        )

    previous_t = ctx["t_ns"]
    if previous_t is not None and t_ns <= previous_t:
        raise PoseLogError(
            f"t_ns must be strictly increasing ({t_ns} after {previous_t} "
            f"on line {ctx['t_line']})",
            line,
        )
    ctx["t_ns"] = t_ns
    ctx["t_line"] = line


def load_records(path) -> List[Dict[str, Any]]:
    """Parse and fully validate a pose JSONL file, returning its records."""
    file_path = Path(path)
    records: List[Dict[str, Any]] = []
    ctx: Dict[str, Any] = {
        "session_id": None,
        "session_line": None,
        "source": None,
        "source_line": None,
        "t_ns": None,
        "t_line": None,
    }
    with file_path.open("rb") as handle:
        for line_no, raw in enumerate(handle, 1):
            if raw.endswith(b"\n"):
                raw = raw[:-1]
            if raw.endswith(b"\r"):
                raw = raw[:-1]
            if not raw.strip():
                raise PoseLogError("empty line is not allowed", line_no)
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise PoseLogError(f"invalid UTF-8: {exc}", line_no) from None
            try:
                record = json.loads(
                    text,
                    object_pairs_hook=_pairs_hook,
                    parse_constant=_reject_constant,
                )
            except ValueError as exc:
                raise PoseLogError(f"invalid JSON: {exc}", line_no) from None
            if _find_non_finite(record):
                raise PoseLogError("non-finite number is not allowed", line_no)
            _validate_record(record, line_no, ctx)
            records.append(record)
    if not records:
        raise PoseLogError("file contains no records")
    return records


def summarize(records: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Summarize one validated session; tracked path never bridges gaps."""
    first = records[0]
    tracking_counts = {state: 0 for state in TRACKING_STATES}
    tracked_path_m = 0.0
    previous_tracked: Optional[List[float]] = None
    for record in records:
        state = record["tracking"]
        tracking_counts[state] += 1
        if state == TRACKING:
            position = [float(c) for c in record["position_m"]]
            if previous_tracked is not None:
                tracked_path_m += math.dist(previous_tracked, position)
            previous_tracked = position
        else:
            previous_tracked = None
    duration_s = (records[-1]["t_ns"] - first["t_ns"]) / 1_000_000_000
    return {
        "source": first["source"],
        "session_id": first["session_id"],
        "frame": first["frame"],
        "sample_count": len(records),
        "tracking_counts": tracking_counts,
        "duration_s": duration_s,
        "tracked_path_m": tracked_path_m,
    }


def replay_lines(records: Sequence[Dict[str, Any]]) -> List[str]:
    """Serialize validated records back to JSONL, preserving order and extras."""
    return [
        json.dumps(
            record,
            ensure_ascii=True,
            allow_nan=False,
            separators=(",", ":"),
        )
        for record in records
    ]


def _emit(text: str) -> None:
    data = text.encode("utf-8")
    buffer = getattr(sys.stdout, "buffer", None)
    if buffer is not None:
        buffer.write(data)
        buffer.flush()
    else:
        sys.stdout.write(text)
        sys.stdout.flush()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pose_replay.py",
        description="Validate, summarize and replay pose JSONL logs.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("validate", help="validate a pose JSONL file").add_argument(
        "file", help="path to pose JSONL file"
    )
    sub.add_parser("summarize", help="print a JSON summary").add_argument(
        "file", help="path to pose JSONL file"
    )
    sub.add_parser(
        "replay", help="re-emit validated records in original order"
    ).add_argument("file", help="path to pose JSONL file")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        records = load_records(args.file)
    except PoseLogError as exc:
        print(f"pose_replay.py: error: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(
            f"pose_replay.py: error: cannot read {args.file}: {exc}",
            file=sys.stderr,
        )
        return 1

    if args.command == "validate":
        first = records[0]
        _emit(
            "validate: OK "
            f"(records={len(records)}, session_id={first['session_id']!r}, "
            f"source={first['source']})\n"
        )
    elif args.command == "summarize":
        _emit(json.dumps(summarize(records), allow_nan=False, indent=2) + "\n")
    elif args.command == "replay":
        _emit("".join(line + "\n" for line in replay_lines(records)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
