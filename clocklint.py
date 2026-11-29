"""ClockLint: bounded weekly iCalendar start-time review."""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

VERSION = "0.1.0"
UTC = timezone.utc
DAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
MAX_BYTES = 1_048_576
MAX_CANDIDATES = 100_000
MAX_EVENTS = 100
MAX_WINDOW_DAYS = 3660


class InputError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise InputError(message)


def zone(name):
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise InputError(f"unknown or invalid IANA time zone: {name!r}") from exc


def wall(value):
    require(bool(re.fullmatch(r"[0-9]{8}T[0-9]{6}", value)), "expected YYYYMMDDTHHMMSS (seconds required)")
    try:
        dt = datetime.strptime(value, "%Y%m%dT%H%M%S")
    except ValueError as exc:
        raise InputError(f"invalid DATE-TIME: {value}") from exc
    require(1901 <= dt.year <= 2099, "supported DATE-TIME years are 1901–2099")
    return dt


def date_arg(value):
    require(bool(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value)), "expected YYYY-MM-DD")
    try:
        dt = date.fromisoformat(value)
    except ValueError as exc:
        raise InputError(f"invalid review date: {value}") from exc
    require(1901 <= dt.year <= 2099, "supported review years are 1901–2099")
    return dt


def parse_property(line):
    head, sep, value = line.partition(":")
    require(sep and head, f"invalid content line: {line[:60]!r}")
    parts = head.split(";")
    name = parts[0].upper()
    require(bool(re.fullmatch(r"[A-Z0-9-]+", name)), "invalid property name")
    params = {}
    for part in parts[1:]:
        key, sep, val = part.partition("=")
        key = key.upper()
        require(sep and key and val and key not in params, "invalid or duplicate property parameter")
        if val.startswith('"') and val.endswith('"'):
            val = val[1:-1]
        require(bool(re.fullmatch(r"[A-Za-z0-9_+./-]+", val)), f"unsupported parameter value: {val!r}")
        params[key] = val
    return name, params, value


def parse_timestamp(params, value):
    require(set(params) <= {"TZID", "VALUE"}, "unsupported DATE-TIME parameters")
    require(params.get("VALUE", "DATE-TIME").upper() == "DATE-TIME", "all-day/non DATE-TIME values are unsupported")
    if value.endswith("Z"):
        require("TZID" not in params, "UTC DATE-TIME cannot have TZID")
        return wall(value[:-1]), "UTC", "utc"
    require("TZID" in params, "floating DATE-TIME unsupported: explicit TZID or UTC Z required")
    tz = params["TZID"]
    zone(tz)
    return wall(value), tz, "local"


def parse_calendar(path):
    with Path(path).open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    require(len(raw) <= MAX_BYTES, "input exceeds 1 MiB")
    try:
        source = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InputError("input must be UTF-8") from exc
    lines = []
    for line in source.splitlines():
        if line.startswith((" ", "\t")):
            require(bool(lines), "orphan folded content line")
            lines[-1] += line[1:]
        else:
            require(bool(line), "blank content line")
            lines.append(line)
    require(bool(lines) and lines[0].upper() == "BEGIN:VCALENDAR" and lines[-1].upper() == "END:VCALENDAR",
            "expected one VCALENDAR envelope")
    events, current, meta = [], None, set()
    for line in lines[1:-1]:
        name, params, value = parse_property(line)
        if name == "BEGIN":
            require(not params and value.upper() == "VEVENT" and current is None,
                    f"unsupported component: {value} (only VEVENT; no VTIMEZONE or VALARM)")
            current = {}
        elif name == "END":
            require(not params and value.upper() == "VEVENT" and current is not None, "unexpected END component")
            events.append(parse_event(current, len(events) + 1))
            require(len(events) <= MAX_EVENTS, "too many events (max 100)")
            current = None
        elif current is None:
            require(name in {"VERSION", "PRODID", "CALSCALE"} and not params,
                    f"unsupported VCALENDAR property: {name}")
            require(name not in meta, f"duplicate VCALENDAR property: {name}")
            meta.add(name)
            if name == "VERSION":
                require(value == "2.0", "only VERSION:2.0 is supported")
            if name == "CALSCALE":
                require(value.upper() == "GREGORIAN", "only Gregorian calendar supported")
        else:
            require(name in {"DTSTART", "RRULE", "EXDATE", "UID", "DTSTAMP", "SUMMARY"},
                    f"unsupported VEVENT property: {name} (ClockLint reviews starts only)")
            require(name == "EXDATE" or name not in current, f"duplicate VEVENT property: {name}")
            current.setdefault(name, []).append((params, value))
    require(current is None and bool(events), "expected at least one complete VEVENT")
    require("VERSION" in meta, "missing VERSION:2.0")
    return events


def parse_event(props, number):
    require("DTSTART" in props, f"event {number}: missing DTSTART")
    start, tz, mode = parse_timestamp(*props["DTSTART"][0])
    for name in ("UID", "DTSTAMP", "SUMMARY"):
        if name in props:
            require(not props[name][0][0], f"unsupported {name} parameters")
    exclusions = set()
    for params, values in props.get("EXDATE", []):
        for value in values.split(","):
            dt, ex_tz, ex_mode = parse_timestamp(params, value)
            require((ex_tz, ex_mode) == (tz, mode), "EXDATE must use the same TZID/UTC form as DTSTART")
            exclusions.add(dt)
    interval, weekdays, count, until = 1, [start.weekday()], 1, None
    if "RRULE" in props:
        params, rule = props["RRULE"][0]
        require(not params, "RRULE parameters unsupported")
        fields = {}
        for item in rule.split(";"):
            key, sep, val = item.partition("=")
            key = key.upper()
            require(sep and val and key not in fields, "invalid or duplicate RRULE field")
            require(key in {"FREQ", "INTERVAL", "BYDAY", "COUNT", "UNTIL", "WKST"},
                    f"unsupported RRULE field: {key}")
            fields[key] = val
        require(fields.get("FREQ", "").upper() == "WEEKLY", "only FREQ=WEEKLY is supported")
        require(fields.get("WKST", "MO").upper() == "MO", "only WKST=MO is supported")
        require(not ("COUNT" in fields and "UNTIL" in fields), "COUNT and UNTIL are mutually exclusive")
        def positive(key, default):
            value = fields.get(key)
            if value is None:
                return default
            require(bool(re.fullmatch(r"[0-9]{1,5}", value)) and 1 <= int(value) <= MAX_CANDIDATES,
                    f"{key} must be a positive integer below 100000")
            return int(value)
        interval, count = positive("INTERVAL", 1), positive("COUNT", None)
        if "BYDAY" in fields:
            codes = fields["BYDAY"].upper().split(",")
            require(all(c in DAYS for c in codes) and len(set(codes)) == len(codes),
                    "BYDAY must list distinct weekday codes MO,TU,WE,TH,FR,SA,SU")
            weekdays = sorted(DAYS.index(c) for c in codes)
            require(start.weekday() in weekdays, "DTSTART weekday must be present in BYDAY")
        if "UNTIL" in fields:
            require(fields["UNTIL"].endswith("Z"), "UNTIL must be a UTC DATE-TIME with trailing Z")
            until = wall(fields["UNTIL"][:-1]).replace(tzinfo=UTC)
    return dict(number=number, start=start, tz=tz, exclusions=exclusions, interval=interval,
                weekdays=weekdays, count=count, until=until,
                recurring="RRULE" in props)


def instants(dt, tz):
    """Return distinct UTC instants whose round-trip reproduces the wall time."""
    candidates = set()
    for fold in (0, 1):
        instant = dt.replace(tzinfo=tz, fold=fold).astimezone(UTC)
        if instant.astimezone(tz).replace(tzinfo=None) == dt:
            candidates.add(instant)
    return sorted(candidates)


def iso(dt):
    return dt.isoformat()


def offset_seconds(dt):
    return int(dt.utcoffset().total_seconds())


def review(events, first, last, target):
    rows, warnings = [], []
    candidates = 0
    for event in events:
        start, tz = event["start"], zone(event["tz"])
        previous = None
        valid_count = 0
        week = start.date().toordinal() - start.weekday()
        stop = False
        while week <= last.toordinal() and not stop:
            for day in event["weekdays"]:
                ordinal = week + day
                if ordinal > last.toordinal():
                    break
                dt = datetime.combine(date.fromordinal(ordinal), start.time())
                if dt < start:
                    continue
                if event["count"] is not None and valid_count >= event["count"]:
                    stop = True
                    break
                candidates += 1
                require(candidates <= MAX_CANDIDATES, "candidate limit exceeded (100000); narrow input")
                possible = instants(dt, tz)
                in_window = first <= dt.date() <= last
                # UTC UNTIL is inclusive. A gap has no instant: compare its
                # hypothetical earliest projection only to decide report scope.
                estimate = min(dt.replace(tzinfo=tz, fold=f).astimezone(UTC) for f in (0, 1))
                if event["until"] is not None and (possible[0] if possible else estimate) > event["until"]:
                    stop = True
                    break
                if possible:
                    valid_count += 1
                excluded = dt in event["exclusions"]
                if not in_window:
                    continue
                row = {
                    "event": event["number"], "source_wall": iso(dt),
                    "source_zone": event["tz"], "target_zone": target.key,
                    "status": "excluded" if excluded else ("nonexistent" if not possible else "scheduled"),
                    "source_local": None, "target_local": None, "utc": None,
                    "elapsed_seconds": None, "wall_interval_seconds": None,
                    "dst_interval_delta_seconds": None, "target_offset_shift_seconds": None,
                    "warnings": []
                }
                def warn(code, message):
                    warning = dict(event=event["number"], source_wall=iso(dt), code=code, message=message)
                    warnings.append(warning)
                    row["warnings"].append(code)
                if not possible:
                    warn("NONEXISTENT_SOURCE", "Source wall time does not exist; no instant chosen or counted.")
                elif len(possible) == 2:
                    warn("AMBIGUOUS_SOURCE", "Source wall time occurs twice; earliest instant chosen for review.")
                    row["candidate_utc"] = [iso(x) for x in possible]
                if possible:
                    instant = possible[0]
                    source_local, target_local = instant.astimezone(tz), instant.astimezone(target)
                    row.update(source_local=iso(source_local), target_local=iso(target_local), utc=iso(instant))
                    if not excluded:
                        if previous:
                            prev_wall, prev_instant, prev_target = previous
                            nominal = int((dt - prev_wall).total_seconds())
                            elapsed = int((instant - prev_instant).total_seconds())
                            row.update(elapsed_seconds=elapsed, wall_interval_seconds=nominal,
                                       dst_interval_delta_seconds=elapsed - nominal,
                                       target_offset_shift_seconds=offset_seconds(target_local) - offset_seconds(prev_target))
                        previous = (dt, instant, target_local)
                rows.append(row)
            if not event["recurring"]:
                break
            week += 7 * event["interval"]
    return dict(schema_version=1, window=dict(start=iso(first), end=iso(last), basis="source_local_date"),
                target_zone=target.key, occurrences=rows, warnings=warnings)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=VERSION)
    parser.add_argument("file", type=Path, help="local UTF-8 .ics file")
    parser.add_argument("--from", dest="first", required=True, help="inclusive source-local date YYYY-MM-DD")
    parser.add_argument("--to", dest="last", required=True, help="inclusive source-local date YYYY-MM-DD")
    parser.add_argument("--target-zone", required=True, help="IANA target time zone")
    parser.add_argument("--json", action="store_true", help="emit schema version 1 JSON")
    parser.add_argument("--fail-on-warning", action="store_true", help="exit 1 for ambiguous/nonexistent source times")
    args = parser.parse_args(argv)
    try:
        first, last = date_arg(args.first), date_arg(args.last)
        require(0 <= (last - first).days < MAX_WINDOW_DAYS, "review range must be ordered and at most 3660 days")
        data = review(parse_calendar(args.file), first, last, zone(args.target_zone))
    except (InputError, OSError) as exc:
        print(f"clocklint: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
    else:
        print(f"ClockLint | {first}..{last} | target {args.target_zone} | source-local dates")
        for row in data["occurrences"]:
            print(f"#{row['event']} {row['status']:11} {row['source_local'] or row['source_wall']} "
                  f"[{row['source_zone']}] -> {row['target_local'] or 'no instant'} [{row['target_zone']}]")
            if row["elapsed_seconds"] is not None:
                print(f"  elapsed={row['elapsed_seconds']/3600:g}h; wall={row['wall_interval_seconds']/3600:g}h; "
                      f"DST delta={row['dst_interval_delta_seconds']/3600:+g}h; "
                      f"target UTC offset change={row['target_offset_shift_seconds']/3600:+g}h")
        for warning in data["warnings"]:
            print(f"WARNING #{warning['event']} {warning['source_wall']} {warning['code']}: {warning['message']}")
        print(f"{len(data['occurrences'])} candidate(s) in range; {len(data['warnings'])} warning(s)")
    return 1 if args.fail_on_warning and data["warnings"] else 0


if __name__ == "__main__":
    sys.exit(main())
