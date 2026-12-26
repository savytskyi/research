"""Deterministic UTC operation windows. Unsupported wording stays explicitly unknown."""

from datetime import datetime, timezone
import re

MONTHS = {
    m: n
    for n, m in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split(), 1)
}
MON = "(" + "|".join(MONTHS) + ")"
DATE = rf"\b(\d{{1,2}})\s*{MON}(?:\s+(\d{{4}}|\d{{2}})(?!\d))?"
DTG = re.compile(r"^(\d{2})(\d{2})(\d{2})Z\s+([A-Z]{3})\s+(\d{4}|\d{2})$", re.I)


def iso(value):
    return value.isoformat().replace("+00:00", "Z")


def year(value, default):
    n = int(value) if value else default
    return 2000 + n if n < 100 else n


def date_time(value):
    m = DTG.fullmatch(str(value or "").strip())
    if not m:
        return ""
    d, h, mn, mo, y = m.groups()
    try:
        return iso(
            datetime(
                year(y, 0),
                MONTHS[mo.upper()],
                int(d),
                int(h),
                int(mn),
                tzinfo=timezone.utc,
            )
        )
    except (ValueError, KeyError):
        return ""


def explicit_expiry(text):
    m = re.search(
        r"CANCEL THIS (?:MSG|MESSAGE)\s+(\d{6}Z\s+[A-Z]{3}\s+\d{2,4})\b", text, re.I
    )
    return date_time(m.group(1)) if m else ""


def parse_windows(text, published):
    normalized = re.sub(r"\s+", " ", text.upper())
    # Cancellation timestamps belong to warning lifecycle, not operation schedules.
    normalized = re.split(r"\bCANCEL THIS (?:MSG|MESSAGE)\b", normalized)[0]
    pub = datetime.fromisoformat(published.replace("Z", "+00:00"))
    windows = []
    spans = []
    schedules = []
    for daily in re.finditer(
        r"(\d{4})Z\s*(?:TO|THRU|-)\s*(\d{4})Z\s+DAILY", normalized
    ):
        start, end = daily.groups()
        if (
            int(start[:2]) < 24
            and int(start[2:]) < 60
            and int(end[:2]) < 24
            and int(end[2:]) < 60
        ):
            schedules.append(
                (
                    daily.start(),
                    daily.end(),
                    {
                        "kind": "daily_utc",
                        "start_utc": start[:2] + ":" + start[2:],
                        "end_utc": end[:2] + ":" + end[2:],
                        "overnight": end < start,
                        "raw": daily.group(0),
                    },
                )
            )
    solar = re.search(r"SUNRISE TO SUNSET", normalized)
    if solar:
        schedules.append(
            (
                solar.start(),
                solar.end(),
                {"kind": "daily_solar", "raw": solar.group(0), "utc_times": "unknown"},
            )
        )

    def schedule(match):
        preceding = [
            s
            for s in schedules
            if s[1] <= match.start() and match.start() - s[1] <= 250
        ]
        if preceding:
            return max(preceding, key=lambda s: s[1])[2]
        following = [
            s for s in schedules if match.end() <= s[0] and s[0] - match.end() <= 100
        ]
        return min(following, key=lambda s: s[0])[2] if following else {}

    def add(start, end, precision, assumed, match, open_end=False):
        if end and start and end < start:
            return
        item = {
            "from_at": iso(start) if start else "",
            "to_at": iso(end) if end else "",
            "precision": precision,
            "year_assumption": assumed,
            "raw_text": match.group(0),
            "recurrence": schedule(match),
            "open_end": open_end,
        }
        if item not in windows:
            windows.append(item)
        spans.append(match.span())

    full = r"\d{6}Z\s+[A-Z]{3}\s+\d{2,4}"
    for m in re.finditer(rf"({full})\s+(?:TO|THRU|UNTIL)\s+({full})", normalized):
        a, b = map(date_time, m.groups())
        if a and b:
            add(
                datetime.fromisoformat(a.replace("Z", "+00:00")),
                datetime.fromisoformat(b.replace("Z", "+00:00")),
                "minute",
                False,
                m,
            )
    # Shared publication month/year: 091820Z TO 092101Z (no month in source).
    for m in re.finditer(
        r"\b(\d{6}Z)\s+(?:TO|THRU|UNTIL)\s+(\d{6}Z)(?!\s+[A-Z]{3}\s+\d)", normalized
    ):
        if any(a <= m.start() < b for a, b in spans):
            continue
        a, b = m.groups()
        a = date_time(f"{a} {pub.strftime('%b').upper()} {pub.year}")
        b = date_time(f"{b} {pub.strftime('%b').upper()} {pub.year}")
        if a and b:
            add(
                datetime.fromisoformat(a.replace("Z", "+00:00")),
                datetime.fromisoformat(b.replace("Z", "+00:00")),
                "minute_publication_month_assumption",
                True,
                m,
            )
    # Shared month/year: 120900Z TO 151800Z OCT 26.
    for m in re.finditer(
        rf"(\d{{6}}Z)\s+(?:TO|THRU)\s+(\d{{6}}Z)\s+{MON}\s+(\d{{4}}|\d{{2}})\b",
        normalized,
    ):
        a, b, mo, y = m.groups()
        a = date_time(f"{a} {mo} {y}")
        b = date_time(f"{b} {mo} {y}")
        if a and b:
            add(
                datetime.fromisoformat(a.replace("Z", "+00:00")),
                datetime.fromisoformat(b.replace("Z", "+00:00")),
                "minute",
                False,
                m,
            )

    def make(d, mo, y, end=False):
        return datetime(
            year(y, pub.year),
            MONTHS[mo],
            int(d),
            23 if end else 0,
            59 if end else 0,
            59 if end else 0,
            tzinfo=timezone.utc,
        )

    # Both month names, optional independently explicit years.
    for m in re.finditer(rf"{DATE}\s+(?:THRU|TO|UNTIL)\s+{DATE}", normalized):
        if any(a <= m.start() < b for a, b in spans):
            continue
        d1, mo1, y1, d2, mo2, y2 = m.groups()
        spans.append(m.span())
        try:
            first = make(d1, mo1, y1)
            last = make(d2, mo2, y2, True)
            if not y2 and last < first:
                last = last.replace(year=first.year + 1)
            add(first, last, "day", not y1 or not y2, m)
        except ValueError:
            pass
    # Shared month: 13 THRU 26 OCT [26].
    for m in re.finditer(rf"\b(\d{{1,2}})\s+(?:THRU|TO|UNTIL)\s+{DATE}", normalized):
        if any(a <= m.start() < b for a, b in spans):
            continue
        d1, d2, mo, y = m.groups()
        spans.append(m.span())
        try:
            add(make(d1, mo, y), make(d2, mo, y, True), "day", not y, m)
        except ValueError:
            pass
    for m in re.finditer(
        rf"\b(\d{{1,2}}(?:\s*,\s*\d{{1,2}})+(?:\s*,?\s*AND\s+\d{{1,2}})?)\s+{MON}(?:\s+(\d{{4}}|\d{{2}})(?!\d))?",
        normalized,
    ):
        if any(a <= m.start() < b for a, b in spans):
            continue
        days, mo, y = m.groups()
        spans.append(m.span())
        for day in re.findall(r"\d{1,2}", days):
            try:
                add(make(day, mo, y), make(day, mo, y, True), "day", not y, m)
            except ValueError:
                pass
    for m in re.finditer(rf"\b(?:UNTIL|THRU|THROUGH)\s+{DATE}", normalized):
        if any(a <= m.start() < b for a, b in spans):
            continue
        d, mo, y = m.groups()
        try:
            last = make(d, mo, y, True)
            if not y and last.date() < pub.date():
                last = last.replace(year=pub.year + 1)
            add(None, last, "day", not y, m)
        except ValueError:
            pass
    for m in re.finditer(rf"\b(?:FROM|COMMENCING|EFFECTIVE)\s+({full})", normalized):
        value = date_time(m.group(1))
        if value:
            add(
                datetime.fromisoformat(value.replace("Z", "+00:00")),
                None,
                "minute",
                False,
                m,
                True,
            )
    for m in re.finditer(r"\bUNTIL (?:FURTHER|FUTHER) NOTICE\b", normalized):
        add(None, None, "unknown", False, m, True)
    if schedules and not windows:
        for _, _, recurrence in schedules:
            windows.append(
                {
                    "from_at": "",
                    "to_at": "",
                    "precision": "unknown",
                    "year_assumption": False,
                    "raw_text": recurrence["raw"],
                    "recurrence": recurrence,
                    "open_end": True,
                }
            )

    return windows


def validity_details(text, published):
    windows = parse_windows(text, published)
    expiry = explicit_expiry(text)
    starts = [w["from_at"] for w in windows if w["from_at"]]
    ends = [w["to_at"] for w in windows if w["to_at"]]
    start = min(starts, default="")
    end = max(ends, default="")
    basis = "source_operation_windows" if windows else "interval_unknown"
    if any(w["year_assumption"] for w in windows):
        basis += ";publication_year_assumption"
    if len(windows) > 1:
        basis += ";multiple_windows_envelope"
    if expiry:
        basis = "explicit_self_cancellation_time;" + basis
        if not windows:
            end = expiry
    return start, end, basis, windows
