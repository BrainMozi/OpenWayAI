"""Tests for pose_replay.py (job A pose JSONL contract)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pose_replay as pr  # noqa: E402

FIXTURE = ROOT / "fixtures" / "pose-synthetic.jsonl"
SCRIPT = ROOT / "pose_replay.py"


def make_record(**overrides):
    record = {
        "schema_version": "0.1",
        "session_id": "session-1",
        "source": "arcore",
        "frame": "arcore_session",
        "t_ns": 0,
        "tracking": "TRACKING",
        "position_m": [0.0, 0.0, 0.0],
        "orientation_xyzw": [0.0, 0.0, 0.0, 1.0],
    }
    record.update(overrides)
    return record


def paused_record(t_ns, tracking="PAUSED", **overrides):
    fields = {
        "t_ns": t_ns,
        "tracking": tracking,
        "position_m": None,
        "orientation_xyzw": None,
    }
    fields.update(overrides)
    return make_record(**fields)


class TempFilesMixin:
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmpdir = Path(self._tmp.name)

    def write_raw(self, content, name="log.jsonl"):
        path = self.tmpdir / name
        data = content.encode("utf-8") if isinstance(content, str) else content
        path.write_bytes(data)
        return path

    def write_records(self, records, name="log.jsonl"):
        text = "".join(json.dumps(r) + "\n" for r in records)
        return self.write_raw(text, name)

    def assert_rejected(self, path, line=None, fragment=None):
        with self.assertRaises(pr.PoseLogError) as cm:
            pr.load_records(path)
        if line is not None:
            self.assertEqual(cm.exception.line, line)
        if fragment is not None:
            self.assertIn(fragment, str(cm.exception))
        return cm.exception


class ContractTests(TempFilesMixin, unittest.TestCase):
    def test_minimal_valid_record(self):
        path = self.write_records([make_record()])
        records = pr.load_records(path)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["session_id"], "session-1")

    def test_extra_fields_are_preserved(self):
        record = make_record(extra={"tag": "keep"}, note="中文备注")
        path = self.write_records([record])
        loaded = pr.load_records(path)
        self.assertEqual(loaded[0]["extra"], {"tag": "keep"})
        self.assertEqual(loaded[0]["note"], "中文备注")
        line = pr.replay_lines(loaded)[0]
        self.assertEqual(json.loads(line), record)

    def test_non_tracking_states_require_null_pose(self):
        for state in ("PAUSED", "STOPPED"):
            with self.subTest(state=state):
                path = self.write_records([paused_record(0, state)])
                self.assertEqual(pr.load_records(path)[0]["tracking"], state)

    def test_non_tracking_with_position_rejected(self):
        for state in ("PAUSED", "STOPPED"):
            with self.subTest(state=state):
                record = paused_record(0, state, position_m=[0.0, 0.0, 0.0])
                path = self.write_records([record])
                self.assert_rejected(path, line=1, fragment="position_m must be null")

    def test_non_tracking_with_orientation_rejected(self):
        record = paused_record(0, "PAUSED", orientation_xyzw=[0.0, 0.0, 0.0, 1.0])
        path = self.write_records([record])
        self.assert_rejected(path, line=1, fragment="orientation_xyzw must be null")

    def test_tracking_requires_arrays(self):
        cases = {
            "null position": make_record(position_m=None),
            "null orientation": make_record(orientation_xyzw=None),
            "null both": paused_record(0, "TRACKING"),
        }
        for label, record in cases.items():
            with self.subTest(label=label):
                path = self.write_records([record])
                self.assert_rejected(path, line=1)

    def test_missing_required_fields(self):
        for field in pr.REQUIRED_FIELDS:
            with self.subTest(field=field):
                record = make_record()
                del record[field]
                path = self.write_records([record])
                self.assert_rejected(path, line=1, fragment=field)

    def test_schema_version(self):
        for bad in ("0.2", "1.0", 0.1, None):
            with self.subTest(bad=bad):
                path = self.write_records([make_record(schema_version=bad)])
                self.assert_rejected(path, line=1, fragment="schema_version")

    def test_session_id(self):
        for bad in ("", 123, None, ["s"]):
            with self.subTest(bad=bad):
                path = self.write_records([make_record(session_id=bad)])
                self.assert_rejected(path, line=1, fragment="session_id")

    def test_source(self):
        for bad in ("arcore_real", "", "Synthetic", 1, None):
            with self.subTest(bad=bad):
                path = self.write_records([make_record(source=bad)])
                self.assert_rejected(path, line=1, fragment="source")

    def test_frame(self):
        for bad in ("world", "arcore", "", None):
            with self.subTest(bad=bad):
                path = self.write_records([make_record(frame=bad)])
                self.assert_rejected(path, line=1, fragment="frame")

    def test_tracking_value(self):
        for bad in ("tracking", "LOST", "", None, 1):
            with self.subTest(bad=bad):
                record = make_record(tracking=bad)
                if bad != "TRACKING":
                    record["position_m"] = None
                    record["orientation_xyzw"] = None
                path = self.write_records([record])
                self.assert_rejected(path, line=1, fragment="tracking")

    def test_t_ns_must_be_non_negative_integer(self):
        cases = {
            "negative": -1,
            "above Android long range": 1 << 63,
            "bool true": True,
            "bool false": False,
            "float": 1.0,
            "string": "0",
            "null": None,
        }
        for label, bad in cases.items():
            with self.subTest(label=label):
                path = self.write_records([make_record(t_ns=bad)])
                self.assert_rejected(path, line=1, fragment="t_ns")

    def test_t_ns_must_strictly_increase(self):
        for label, second_t in (("duplicate", 0), ("decreasing", -5)):
            with self.subTest(label=label):
                records = [make_record(t_ns=0)]
                records.append(make_record(t_ns=0 if label == "duplicate" else 5))
                if label == "decreasing":
                    # first record at t=10, second at t=5
                    records[0]["t_ns"] = 10
                    records[1]["t_ns"] = 5
                else:
                    records[1]["t_ns"] = 0
                path = self.write_records(records)
                self.assert_rejected(path, line=2, fragment="strictly increasing")

    def test_t_ns_after_large_gap_ok(self):
        records = [make_record(t_ns=0), make_record(t_ns=10**15)]
        path = self.write_records(records)
        self.assertEqual(len(pr.load_records(path)), 2)

    def test_position_shape_and_types(self):
        bad_values = [
            [0.0, 0.0],
            [0.0, 0.0, 0.0, 0.0],
            [0.0, "1", 0.0],
            [0.0, True, 0.0],
            [0.0, 10**400, 0.0],
            {"x": 0.0, "y": 0.0, "z": 0.0},
            "0,0,0",
        ]
        for bad in bad_values:
            with self.subTest(bad=bad):
                path = self.write_records([make_record(position_m=bad)])
                self.assert_rejected(path, line=1, fragment="position_m")

    def test_quaternion_shape_and_unit_norm(self):
        bad_values = [
            [0.0, 0.0, 0.0],
            [0.0, 0.0, 0.0, 1.0, 0.0],
            [0.0, 0.0, 0.0, 0.0],
            [0.0, 0.0, 0.0, 1.002],
            [0.0, 0.0, 0.0, 0.998],
            [0.0, 0.0, 0.0, "1"],
            [0.0, 0.0, 0.0, True],
            None,
        ]
        for bad in bad_values:
            with self.subTest(bad=bad):
                path = self.write_records([make_record(orientation_xyzw=bad)])
                self.assert_rejected(path, line=1, fragment="orientation_xyzw")

    def test_quaternion_within_tolerance_accepted(self):
        for scale in (1.0005, 0.9995):
            with self.subTest(scale=scale):
                q = [0.0, 0.0, 0.0, scale]
                path = self.write_records([make_record(orientation_xyzw=q)])
                self.assertEqual(len(pr.load_records(path)), 1)

    def test_mixed_session_id_rejected(self):
        records = [
            make_record(t_ns=0),
            make_record(t_ns=1, session_id="session-2"),
        ]
        path = self.write_records(records)
        self.assert_rejected(path, line=2, fragment="session_id")

    def test_mixed_source_rejected(self):
        records = [
            make_record(t_ns=0, source="arcore"),
            make_record(t_ns=1, source="synthetic"),
        ]
        path = self.write_records(records)
        self.assert_rejected(path, line=2, fragment="source")

    def test_empty_file_rejected(self):
        path = self.write_raw("")
        self.assert_rejected(path, line=None, fragment="no records")

    def test_blank_line_rejected(self):
        valid = json.dumps(make_record())
        path = self.write_raw(valid + "\n\n" + valid + "\n")
        self.assert_rejected(path, line=2, fragment="empty line")

    def test_duplicate_key_rejected(self):
        raw = (
            '{"schema_version":"0.1","session_id":"s","source":"arcore",'
            '"frame":"arcore_session","t_ns":0,"tracking":"TRACKING",'
            '"position_m":[0,0,0],"orientation_xyzw":[0,0,0,1],'
            '"note":"a","note":"b"}\n'
        )
        path = self.write_raw(raw)
        self.assert_rejected(path, line=1, fragment="duplicate JSON key")

    def test_duplicate_nested_key_rejected(self):
        record = make_record()
        raw = json.dumps(record)[:-1] + ',"extra":{"a":1,"a":2}}\n'
        path = self.write_raw(raw)
        self.assert_rejected(path, line=1, fragment="duplicate JSON key")

    def test_nan_and_infinity_rejected(self):
        base = json.dumps(make_record())
        nan_line = base.replace("[0.0, 0.0, 0.0]", "[NaN, 0.0, 0.0]", 1)
        inf_line = base.replace("[0.0, 0.0, 0.0]", "[Infinity, 0.0, 0.0]", 1)
        for label, line_text in (("NaN", nan_line), ("Infinity", inf_line)):
            with self.subTest(label=label):
                path = self.write_raw(json.dumps(make_record()) + "\n" + line_text + "\n")
                self.assert_rejected(path, line=2)

    def test_overflowing_number_rejected(self):
        base = json.dumps(make_record())
        line_text = base.replace("[0.0, 0.0, 0.0]", "[1e400, 0.0, 0.0]", 1)
        path = self.write_raw(line_text + "\n")
        self.assert_rejected(path, line=1, fragment="non-finite")

    def test_non_object_line_rejected(self):
        for raw in ("[1, 2, 3]\n", '"text"\n', "42\n", "null\n"):
            with self.subTest(raw=raw):
                path = self.write_raw(raw)
                self.assert_rejected(path, line=1, fragment="JSON object")

    def test_invalid_json_rejected_with_line(self):
        good = json.dumps(make_record())
        path = self.write_raw(good + "\n" + '{"schema_version": "0.1",\n')
        self.assert_rejected(path, line=2, fragment="invalid JSON")

    def test_invalid_utf8_rejected_with_line(self):
        good = (json.dumps(make_record()) + "\n").encode("utf-8")
        path = self.write_raw(good + b"\xff\xfe\n")
        self.assert_rejected(path, line=2, fragment="UTF-8")

    def test_missing_pose_file_raises_oserror(self):
        with self.assertRaises(OSError):
            pr.load_records(self.tmpdir / "missing.jsonl")


class FixtureTests(unittest.TestCase):
    def test_fixture_valid_and_has_pause_gap(self):
        records = pr.load_records(FIXTURE)
        self.assertEqual(len(records), 8)
        states = [r["tracking"] for r in records]
        self.assertEqual(
            states,
            [
                "TRACKING",
                "TRACKING",
                "TRACKING",
                "PAUSED",
                "PAUSED",
                "TRACKING",
                "TRACKING",
                "TRACKING",
            ],
        )
        self.assertTrue(all(r["source"] == "synthetic" for r in records))
        self.assertTrue(all(r["session_id"] == "synthetic-session-0001" for r in records))
        self.assertTrue(all("not a real device" in r["note"] for r in records))

    def test_fixture_summary(self):
        summary = pr.summarize(pr.load_records(FIXTURE))
        self.assertEqual(
            list(summary.keys()),
            [
                "source",
                "session_id",
                "frame",
                "sample_count",
                "tracking_counts",
                "duration_s",
                "tracked_path_m",
            ],
        )
        self.assertEqual(summary["source"], "synthetic")
        self.assertEqual(summary["session_id"], "synthetic-session-0001")
        self.assertEqual(summary["frame"], "arcore_session")
        self.assertEqual(summary["sample_count"], 8)
        self.assertEqual(
            summary["tracking_counts"],
            {"TRACKING": 6, "PAUSED": 2, "STOPPED": 0},
        )
        self.assertAlmostEqual(summary["duration_s"], 0.7)
        self.assertEqual(summary["tracked_path_m"], 3.0)

    def test_fixture_has_two_tracked_segments(self):
        records = pr.load_records(FIXTURE)
        segments = 0
        previous = None
        for record in records:
            if record["tracking"] == "TRACKING" and previous != "TRACKING":
                segments += 1
            previous = record["tracking"]
        self.assertEqual(segments, 2)


class SummaryTests(TempFilesMixin, unittest.TestCase):
    def test_half_hour_synthetic_roundtrip(self):
        samples = (
            make_record(source="synthetic", t_ns=i * 100_000_000,
                        position_m=[i * 0.125, 0, 0])
            if i % 100 < 80 else paused_record(i * 100_000_000, source="synthetic")
            for i in range(18_000)
        )
        records = pr.load_records(self.write_records(samples))
        summary = pr.summarize(records)
        self.assertEqual(summary["sample_count"], 18_000)
        self.assertEqual(summary["tracking_counts"], {"TRACKING": 14_400, "PAUSED": 3_600, "STOPPED": 0})
        self.assertEqual(summary["tracked_path_m"], 1_777.5)
        replay = self.write_raw("\n".join(pr.replay_lines(records)) + "\n", "replay.jsonl")
        self.assertEqual(pr.load_records(replay), records)

    def test_tracked_path_does_not_bridge_pause(self):
        records = [
            make_record(t_ns=0, position_m=[0.0, 0.0, 0.0]),
            make_record(t_ns=1, position_m=[1.0, 0.0, 0.0]),
            paused_record(2, "PAUSED"),
            make_record(t_ns=3, position_m=[10.0, 0.0, 0.0]),
            make_record(t_ns=4, position_m=[11.0, 0.0, 0.0]),
        ]
        summary = pr.summarize(pr.load_records(self.write_records(records)))
        self.assertEqual(summary["tracked_path_m"], 2.0)
        self.assertEqual(summary["tracking_counts"]["PAUSED"], 1)
        self.assertEqual(summary["tracking_counts"]["TRACKING"], 4)

    def test_stopped_also_breaks_tracking(self):
        records = [
            make_record(t_ns=0, position_m=[0.0, 0.0, 0.0]),
            paused_record(1, "STOPPED"),
            make_record(t_ns=2, position_m=[5.0, 0.0, 0.0]),
            make_record(t_ns=3, position_m=[6.0, 0.0, 0.0]),
        ]
        summary = pr.summarize(pr.load_records(self.write_records(records)))
        self.assertEqual(summary["tracked_path_m"], 1.0)
        self.assertEqual(summary["tracking_counts"]["STOPPED"], 1)

    def test_leading_pause_not_bridged(self):
        records = [
            paused_record(0, "PAUSED"),
            make_record(t_ns=1, position_m=[0.0, 0.0, 0.0]),
            paused_record(2, "PAUSED"),
            make_record(t_ns=3, position_m=[2.0, 0.0, 0.0]),
        ]
        summary = pr.summarize(pr.load_records(self.write_records(records)))
        self.assertEqual(summary["tracked_path_m"], 0.0)
        self.assertEqual(summary["tracking_counts"]["TRACKING"], 2)

    def test_diagonal_distance(self):
        records = [
            make_record(t_ns=0, position_m=[0.0, 0.0, 0.0]),
            make_record(t_ns=1, position_m=[3.0, 4.0, 0.0]),
        ]
        summary = pr.summarize(pr.load_records(self.write_records(records)))
        self.assertEqual(summary["tracked_path_m"], 5.0)

    def test_single_sample_summary(self):
        path = self.write_records([paused_record(123, "STOPPED")])
        summary = pr.summarize(pr.load_records(path))
        self.assertEqual(summary["sample_count"], 1)
        self.assertEqual(summary["duration_s"], 0.0)
        self.assertEqual(summary["tracked_path_m"], 0.0)
        self.assertEqual(
            summary["tracking_counts"],
            {"TRACKING": 0, "PAUSED": 0, "STOPPED": 1},
        )


class CliTests(TempFilesMixin, unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=str(ROOT),
            timeout=60,
        )

    def test_validate_fixture(self):
        result = self.run_cli("validate", str(FIXTURE))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("OK", result.stdout)
        self.assertIn("synthetic", result.stdout)

    def test_summarize_fixture(self):
        result = self.run_cli("summarize", str(FIXTURE))
        self.assertEqual(result.returncode, 0, result.stderr)
        summary = json.loads(result.stdout)
        self.assertEqual(summary, pr.summarize(pr.load_records(FIXTURE)))
        self.assertEqual(summary["tracked_path_m"], 3.0)

    def test_replay_fixture_preserves_records_and_order(self):
        result = self.run_cli("replay", str(FIXTURE))
        self.assertEqual(result.returncode, 0, result.stderr)
        output_lines = [ln for ln in result.stdout.splitlines() if ln]
        expected = [
            json.loads(line)
            for line in FIXTURE.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.assertEqual(len(output_lines), len(expected))
        replayed = [json.loads(line) for line in output_lines]
        self.assertEqual(replayed, expected)
        times = [r["t_ns"] for r in replayed]
        self.assertEqual(times, sorted(set(times)))
        self.assertTrue(all("note" in r for r in replayed))

    def test_replay_is_deterministic_no_wall_time(self):
        first = self.run_cli("replay", str(FIXTURE))
        second = self.run_cli("replay", str(FIXTURE))
        self.assertEqual(first.returncode, 0)
        self.assertEqual(first.stdout, second.stdout)
        replayed = [json.loads(line) for line in first.stdout.splitlines() if line]
        expected_keys = set(make_record().keys()) | {"note"}
        for record in replayed:
            self.assertEqual(set(record.keys()), expected_keys)

    def test_validate_invalid_reports_line_and_nonzero(self):
        good = json.dumps(make_record(t_ns=0))
        bad = json.dumps(make_record(t_ns=0))
        path = self.write_raw(good + "\n" + bad + "\n")
        result = self.run_cli("validate", str(path))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("line 2", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_summarize_invalid_reports_line_and_nonzero(self):
        good = json.dumps(make_record(t_ns=0))
        bad = json.dumps(make_record(t_ns=1, position_m=[0.0, 0.0]))
        path = self.write_raw(good + "\n" + bad + "\n")
        result = self.run_cli("summarize", str(path))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("line 2", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_replay_invalid_emits_no_partial_output(self):
        good = json.dumps(make_record(t_ns=0))
        bad = json.dumps(make_record(t_ns=1, tracking="LOST"))
        path = self.write_raw(good + "\n" + bad + "\n")
        result = self.run_cli("replay", str(path))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("line 2", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_empty_file_cli(self):
        path = self.write_raw("")
        for command in ("validate", "summarize", "replay"):
            with self.subTest(command=command):
                result = self.run_cli(command, str(path))
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")
                self.assertIn("no records", result.stderr)

    def test_missing_file_cli(self):
        missing = self.tmpdir / "nope.jsonl"
        result = self.run_cli("validate", str(missing))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cannot read", result.stderr)

    def test_usage_errors(self):
        no_args = self.run_cli()
        self.assertNotEqual(no_args.returncode, 0)
        unknown = self.run_cli("explode", str(FIXTURE))
        self.assertNotEqual(unknown.returncode, 0)


if __name__ == "__main__":
    unittest.main()
