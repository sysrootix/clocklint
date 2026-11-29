# ClockLint v0.1

A small, offline Python CLI for reviewing recurring meeting **start times** before a time-zone move. Compare a source schedule's wall time, actual instant and display time in a second IANA zone, and flag DST surprises. No accounts, calendar writes, telemetry or runtime network access.

## Quickstart

From this checkout, with Python 3.10+ and an installed IANA time-zone database (on most Linux/macOS systems; install Python's `tzdata` separately if unavailable):

```sh
python -m clocklint examples/dst.ics --from 2025-03-01 --to 2025-03-31 --target-zone Europe/London
```

The synthetic New York meeting starts at 09:00 Sundays. Expected results:

| Source (New York) | Target (London) | Elapsed since previous scheduled row |
|---|---|---|
| Mar 2 09:00 −05:00 | Mar 2 14:00 +00:00 | — |
| Mar 9 09:00 −04:00 | Mar 9 13:00 +00:00 | 167h (−1h DST) |
| Mar 16 09:00 −04:00 | Mar 16 13:00 +00:00 | excluded |
| Mar 23 09:00 −04:00 | Mar 23 13:00 +00:00 | 336h |
| Mar 30 09:00 −04:00 | Mar 30 14:00 +01:00 | 168h (target offset +1h) |

Add `--json` for stable schema-version-1 structured output; add `--fail-on-warning` for CI to return 1 when an ambiguous or nonexistent source time is reported. Exit 0 is a completed review (warnings allowed by default), 2 is invalid/unsupported input or a limit error; errors go to stderr with no partial JSON. The date window is inclusive in **each source zone**, not UTC. Results appear in input event order, chronological within each event.

An optional local install (`python -m pip install .`) provides the equivalent `clocklint` command. No package is published by this project.

## Deliberately supported subset

- One UTF-8 VCALENDAR with VERSION:2.0, optional PRODID/CALSCALE:GREGORIAN, 1–100 VEVENTs; folded lines supported. Each event requires one DTSTART.
- DATE-TIME with seconds: `DTSTART;TZID=America/New_York:20250302T090000` or UTC `DTSTART:20250302T140000Z`. TZID must resolve to an installed IANA zone. UTC uses the system UTC zone.
- Optional single `RRULE:FREQ=WEEKLY`: INTERVAL defaults to 1; BYDAY accepts distinct MO..SU (defaults to DTSTART's weekday; DTSTART must be included); WKST defaults to MO and only MO is supported. COUNT (positive, counts valid generated instances before exclusions) or UNTIL (inclusive UTC with Z) may limit the rule, never both. Without either, review ends at the window.
- Optional repeated EXDATE lines or comma-separated values, exact same TZID/UTC form as DTSTART. Excluded instances remain visible but do not affect intervals. UID, DTSTAMP and SUMMARY without params are accepted but not interpreted or emitted.
- All other properties, components and recurrence constructs are rejected explicitly: e.g. VTIMEZONE (no custom zone definitions), RDATE, RECURRENCE-ID/overrides, DTEND, alarms, floating/all-day values, nonweekly recurrence, alternate week starts. This is **not** a full RFC 5545 parser.

### DST and JSON semantics

A source wall time is round-tripped through UTC with both fold settings. For a repeated hour, both candidate UTC instants appear in `candidate_utc`; the earlier is used and a warning is emitted. A gap has no actual instant; the row reports null timestamps and a warning, and does not consume COUNT. This review policy applies even to DTSTART (rather than silently shifting it); it does not claim full RFC behavior. If a gap is near UNTIL, its earliest hypothetical UTC projection is only used to determine report scope. An excluded gap/fold still receives a warning.

`occurrences` reports one row per candidate in the source-local window, including excluded and nonexistent ones; `event` is a 1-based input index. The first scheduled row and skipped rows have null interval fields. For consecutive scheduled rows **within the window**, `elapsed_seconds` measures UTC elapsed time, `wall_interval_seconds` measures nominal source wall duration, `dst_interval_delta_seconds` is their difference, and `target_offset_shift_seconds` measures the target UTC offset change. All non-null timestamps use ISO 8601 offsets, the source_wall field is naive. `warnings` provides structured event/date/code/message entries. Times follow the local machine's time-zone data; pin tzdata externally if reproducibility across environments is essential.

Limits: 1 MiB file, 100 events, shared 100,000 candidate iterations, review window ≤3,660 days, DATE-TIME/review years 1901–2099, INTERVAL/COUNT 1–99,999. Bounds include iterations before the review window to preserve COUNT semantics. Nothing contacts a calendar service.

## Compare and develop

[python-dateutil rrule](https://dateutil.readthedocs.io/en/stable/rrule.html) supports a much broader recurrence vocabulary; [recurring-ical-events](https://github.com/niccokunzmann/python-recurring-ical-events) expands recurring iCalendar events. ClockLint deliberately focuses on auditable side-by-side start-time reports and conservative rejection of unsupported input rather than replacing those general libraries. See [RFC 5545](https://www.rfc-editor.org/rfc/rfc5545) for the full specification, especially recurrence and DATE-TIME rules. No uniqueness claim.

```sh
python -m unittest discover -s tests -v
```

Tests exercise the public module CLI, not private functions. MIT licensed.
