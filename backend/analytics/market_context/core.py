from datetime import date, datetime, timedelta
from bisect import bisect_left
import math
import re
import xml.etree.ElementTree as ET
from bs4 import BeautifulSoup


def parse_tsa(text):
    """Verified Date/Numbers or explicit year headers; never shift comparison columns."""
    soup = BeautifulSoup(text, "html.parser")
    found = {}
    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if not rows:
            continue
        headers = [c.get_text(" ", strip=True) for c in rows[0].find_all(["th", "td"])]
        if not headers or headers[0].lower() != "date":
            continue
        years = {
            i: int(m.group())
            for i, h in enumerate(headers)
            if i and (m := re.search(r"\b20\d{2}\b", h))
        }
        single_value = [h.lower() for h in headers] == ["date", "numbers"]
        if not years and not single_value:
            raise ValueError("TSA year headers unavailable")
        for row in table.find_all("tr")[1:]:
            cells = [c.get_text(" ", strip=True) for c in row.find_all(["td", "th"])]
            if not cells:
                continue
            d = datetime.strptime(cells[0], "%m/%d/%Y").date()
            # Only the column matching the actual row year is an observation.
            columns = (
                [1]
                if single_value
                else [i for i, year in years.items() if year == d.year]
            )
            if len(columns) != 1 or columns[0] >= len(cells):
                raise ValueError("TSA date/year mismatch")
            raw = cells[columns[0]].replace(",", "")
            if raw in ("", "N/A", "—", "-"):
                continue
            if not raw.isdigit() or not 0 <= int(raw) < 10000000:
                raise ValueError("Invalid TSA traveler count")
            key = d.isoformat()
            if key in found and found[key] != int(raw):
                raise ValueError("Conflicting TSA dates")
            found[key] = int(raw)
    if not found:
        raise ValueError("No TSA checkpoint observations")
    return found


def parse_outlook(text, horizon):
    """Summarize published polygon categories, without inventing other probabilities."""
    root = ET.fromstring(text)
    ns = {"k": "http://www.opengis.net/kml/2.2"}
    title = root.findtext("k:Document/k:name", namespaces=ns) or ""
    m = re.fullmatch(
        r"(6-10|8-14) Day Temperature Outlook - Created: (\d{2}/\d{2}/\d{4}) - Valid: (\d{2}/\d{2}/\d{4}) - (\d{2}/\d{2}/\d{4})",
        title,
    )
    if not m or m[1] != horizon:
        raise ValueError("Unexpected CPC outlook identity/dates")
    issued, start, end = [
        datetime.strptime(x, "%m/%d/%Y").date() for x in m.groups()[1:]
    ]
    lo, hi = map(int, horizon.split("-"))
    if (start - issued).days != lo or (end - issued).days != hi:
        raise ValueError("Invalid CPC validity interval")
    categories = {}
    for mark in root.findall(".//k:Placemark", ns):
        label = mark.findtext("k:name", namespaces=ns) or ""
        p = re.fullmatch(
            r"(\d+(?:\.\d+)?)% Chance of (Above|Below|Near) Normal Temperature", label
        )
        if not p or not 0 <= float(p[1]) <= 100:
            raise ValueError("Unexpected CPC probability label")
        categories.setdefault(p[2], []).append(float(p[1]))
    if not categories:
        raise ValueError("Empty CPC outlook")
    return dict(
        publication_date=issued.isoformat(),
        valid_start=start.isoformat(),
        valid_end=end.isoformat(),
        categories=[
            dict(category=k, minimum_probability=min(v), maximum_probability=max(v))
            for k, v in sorted(categories.items())
        ],
        interpretation="Published category probability ranges across mapped polygons; no spatial or demand weighting. Not temperature magnitudes or HDD/CDD forecasts.",
    )


def validate_values(values, frequency):
    if frequency not in ("daily", "weekly", "monthly"):
        raise ValueError("Unsupported context frequency")
    for day, value in values.items():
        d = date.fromisoformat(day)
        if d.isoformat() != day or (frequency == "monthly" and d.day != 1):
            raise ValueError("Invalid observation period")
        if value is not None and (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise ValueError("Invalid nonfinite/nonnumeric observation")


def features(values, frequency, *, trading=False):
    """Exact calendar comparisons; trailing references exclude current and future values."""
    validate_values(values, frequency)
    points = []
    dates = sorted(values)
    previous_quote = None
    for index, day in enumerate(dates):
        value = values[day]
        d = date.fromisoformat(day)

        def get(delta):
            return values.get((d - timedelta(days=delta)).isoformat())

        def pct(a, b):
            return (
                100 * (a / b - 1) if a is not None and b is not None and b > 0 else None
            )

        def mean_window(offset):
            window = [get(i + offset) for i in range(7)]
            return sum(window) / 7 if all(v is not None for v in window) else None

        def year(n):
            try:
                return values.get(d.replace(year=d.year - n).isoformat())
            except ValueError:
                return None

        refs = [get(364 * n) if frequency == "weekly" else year(n) for n in range(1, 6)]
        seasonal = sum(refs) / 5 if all(v is not None for v in refs) else None
        try:
            cutoff = d.replace(year=d.year - 5).isoformat()
        except ValueError:
            cutoff = d.replace(year=d.year - 5, day=28).isoformat()
        history = [
            values[k]
            for k in dates[bisect_left(dates, cutoff) : index]
            if values[k] is not None
        ]
        minimum = {"daily": 1000, "weekly": 208, "monthly": 48}[frequency]
        rank = (
            100
            * (sum(v < value for v in history) + 0.5 * sum(v == value for v in history))
            / len(history)
            if value is not None and len(history) >= minimum
            else None
        )
        previous = (
            values.get(
                (d.replace(day=1) - timedelta(days=1)).replace(day=1).isoformat()
            )
            if frequency == "monthly"
            else get(7 if frequency == "weekly" else 1)
        )
        if trading:
            previous = (
                previous_quote[1]
                if previous_quote and (d - previous_quote[0]).days <= 7
                else None
            )
        points.append(
            dict(
                date=day,
                value=value,
                change=pct(value, previous),
                change_absolute=value - previous
                if value is not None and previous is not None
                else None,
                yoy=pct(value, get(364) if frequency == "weekly" else year(1)),
                average7=mean_window(0)
                if frequency == "daily" and not trading
                else None,
                weekly_change=pct(mean_window(0), mean_window(7))
                if frequency == "daily" and not trading
                else None,
                seasonal_deviation=pct(value, seasonal),
                percentile5y=rank,
            )
        )
        if value is not None:
            previous_quote = (d, value)
    return points


def chart_points(values, frequency, *, limit=400):
    """Retain calendar gaps in bounded browser rows, with no fill of source values."""
    if not values:
        return []
    first, last = date.fromisoformat(min(values)), date.fromisoformat(max(values))
    rows = []
    d = first
    while d <= last:
        rows.append(dict(date=d.isoformat(), value=values.get(d.isoformat())))
        if frequency == "monthly":
            d = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
        else:
            d += timedelta(days=7 if frequency == "weekly" else 1)
    return rows[-limit:]


def weekly_activity(values):
    """Complete Monday–Sunday traveler totals; incomplete weeks remain null."""
    if not values:
        return []
    first, last = date.fromisoformat(min(values)), date.fromisoformat(max(values))
    d = first - timedelta(days=first.weekday())
    totals = {}
    completeness = {}
    while d <= last:
        window = [values.get((d + timedelta(days=i)).isoformat()) for i in range(7)]
        count = sum(v is not None for v in window)
        totals[d.isoformat()] = sum(window) if count == 7 else None
        completeness[d.isoformat()] = count
        d += timedelta(days=7)
    points = features(totals, "weekly")
    return [
        dict(p, reported_days=completeness[p["date"]], expected_days=7) for p in points
    ]
