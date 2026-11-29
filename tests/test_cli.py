"""Black-box tests: all assertions use the public CLI."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def run(path, start="2025-03-01", end="2025-03-31", target="Europe/London", *extra):
    return subprocess.run(
        [sys.executable, "-m", "clocklint", str(path), "--from", start,
         "--to", end, "--target-zone", target, "--json", *extra],
        cwd=ROOT, capture_output=True, text=True, timeout=20,
    )


def fixture(*lines):
    return "\n".join(("BEGIN:VCALENDAR", "VERSION:2.0", "BEGIN:VEVENT", *lines,
                      "END:VEVENT", "END:VCALENDAR", ""))


class CLITests(unittest.TestCase):
    def calendar(self, *lines, start="2025-03-01", end="2025-03-31", target="Europe/London", extra=()):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.ics"
            path.write_text(fixture(*lines), encoding="utf-8")
            return run(path, start, end, target, *extra)

    def rows(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["schema_version"], 1)
        return data["occurrences"], data["warnings"]

    def test_demo(self):
        rows, warnings = self.rows(run(ROOT / "examples/dst.ics"))
        self.assertEqual(warnings, [])
        self.assertEqual([r["status"] for r in rows],
                         ["scheduled", "scheduled", "excluded", "scheduled", "scheduled"])
        self.assertEqual(rows[0]["target_local"], "2025-03-02T14:00:00+00:00")
        self.assertEqual(rows[1]["target_local"], "2025-03-09T13:00:00+00:00")
        self.assertEqual(rows[1]["elapsed_seconds"], 167 * 3600)
        self.assertEqual(rows[1]["dst_interval_delta_seconds"], -3600)
        self.assertEqual(rows[3]["elapsed_seconds"], 336 * 3600)
        self.assertEqual(rows[4]["target_local"], "2025-03-30T14:00:00+01:00")
        self.assertEqual(rows[4]["target_offset_shift_seconds"], 3600)

    def test_gap_count_ignores_nonexistent(self):
        args = ("DTSTART;TZID=America/New_York:20250302T023000", "RRULE:FREQ=WEEKLY;COUNT=3")
        rows, warnings = self.rows(self.calendar(*args))
        self.assertEqual([r["status"] for r in rows], ["scheduled", "nonexistent", "scheduled", "scheduled"])
        self.assertIsNone(rows[1]["utc"])
        self.assertEqual(warnings[0]["code"], "NONEXISTENT_SOURCE")
        self.assertEqual(self.calendar(*args, extra=("--fail-on-warning",)).returncode, 1)

    def test_fold_first_instant(self):
        rows, warnings = self.rows(self.calendar(
            "DTSTART;TZID=America/New_York:20251026T013000", "RRULE:FREQ=WEEKLY;COUNT=3",
            start="2025-10-26", end="2025-11-09"))
        self.assertEqual(warnings[0]["code"], "AMBIGUOUS_SOURCE")
        self.assertEqual(rows[1]["candidate_utc"], ["2025-11-02T05:30:00+00:00", "2025-11-02T06:30:00+00:00"])
        self.assertEqual(rows[1]["source_local"], "2025-11-02T01:30:00-04:00")
        self.assertEqual(rows[2]["dst_interval_delta_seconds"], 3600)

    def test_interval_multiple_weekdays_count_exdate_folded_line(self):
        rows, _ = self.rows(self.calendar("DTSTART:20250305T120000Z",
                                         "RRULE:FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,WE;",
                                         " COUNT=5",
                                         "EXDATE:20250319T120000Z,20250331T120000Z",
                                         end="2025-04-30"))
        self.assertEqual([r["source_wall"][:10] for r in rows],
                         ["2025-03-05", "2025-03-17", "2025-03-19", "2025-03-31", "2025-04-02"])
        self.assertEqual([r["status"] for r in rows],
                         ["scheduled", "scheduled", "excluded", "excluded", "scheduled"])

    def test_until_inclusive_and_window(self):
        rows, _ = self.rows(self.calendar("DTSTART;TZID=Europe/London:20250316T090000",
                                         "RRULE:FREQ=WEEKLY;UNTIL=20250330T080000Z",
                                         start="2025-03-23", end="2025-04-30"))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1]["utc"], "2025-03-30T08:00:00+00:00")
        self.assertIsNone(rows[0]["elapsed_seconds"])

    def test_empty_and_single(self):
        rows, _ = self.rows(self.calendar("DTSTART:20250201T123000Z"))
        self.assertEqual(rows, [])
        rows, _ = self.rows(self.calendar("DTSTART:20250301T123000Z"))
        self.assertEqual(len(rows), 1)

    def test_non_hour_shift(self):
        rows, _ = self.rows(self.calendar("DTSTART;TZID=Australia/Lord_Howe:20250330T090000",
                                         "RRULE:FREQ=WEEKLY;COUNT=2", end="2025-04-06"))
        self.assertEqual(rows[1]["dst_interval_delta_seconds"], 1800)

    def test_rejections(self):
        for line, expected in [
            ("RRULE:FREQ=DAILY", "FREQ=WEEKLY"),
            ("RRULE:FREQ=WEEKLY;BYMONTH=3", "BYMONTH"),
            ("RRULE:FREQ=WEEKLY;COUNT=2;UNTIL=20250330T000000Z", "mutually exclusive"),
            ("RRULE:FREQ=WEEKLY;BYDAY=MO", "weekday"),
            ("RRULE:FREQ=WEEKLY;INTERVAL=0", "positive"),
            ("RRULE:FREQ=WEEKLY;WKST=SU", "WKST=MO"),
            ("RRULE:FREQ=WEEKLY;UNTIL=20250330T000000", "UTC"),
            ("EXDATE:20250308T120000Z", "same TZID"),
            ("RDATE:20250308T120000Z", "RDATE"),
            ("RECURRENCE-ID:20250308T120000Z", "RECURRENCE-ID"),
            ("DTEND:20250308T120000Z", "DTEND"),
        ]:
            with self.subTest(line=line):
                result = self.calendar("DTSTART;TZID=Europe/London:20250301T090000", line)
                self.assertEqual(result.returncode, 2)
                self.assertIn(expected, result.stderr)
                self.assertEqual(result.stdout, "")

    def test_reject_timestamp_forms_and_range(self):
        for value, expected in [
            ("DTSTART:20250301T090000", "floating"),
            ("DTSTART;VALUE=DATE:20250301", "all-day"),
            ("DTSTART;TZID=Fake/Zone:20250301T090000", "IANA"),
        ]:
            with self.subTest(value=value):
                result = self.calendar(value)
                self.assertEqual(result.returncode, 2)
                self.assertIn(expected, result.stderr)
        result = self.calendar("DTSTART:20250301T090000Z", end="2099-03-31")
        self.assertEqual(result.returncode, 2)
        self.assertIn("3660", result.stderr)

    def test_candidate_cap(self):
        # 20+ weekly events with daily BYDAY across a century exceed 100k work units.
        event = "\n".join(("BEGIN:VEVENT", "DTSTART:19010101T090000Z",
                            "RRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR,SA,SU",
                            "END:VEVENT"))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.ics"
            path.write_text("BEGIN:VCALENDAR\nVERSION:2.0\n" + "\n".join([event] * 4)
                            + "\nEND:VCALENDAR\n", encoding="utf-8")
            result = run(path, "2025-03-01", "2025-03-31")
        self.assertEqual(result.returncode, 2)
        self.assertIn("candidate limit", result.stderr)


if __name__ == "__main__":
    unittest.main()
