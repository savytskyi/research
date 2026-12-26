"""Period normalization without resampling. Weekly labels retain source weekdays."""

from datetime import datetime, timedelta, timezone

FREQUENCIES = ("hourly", "daily", "weekly", "monthly", "quarterly", "annual")


def period(value, frequency):
    if frequency not in FREQUENCIES:
        raise ValueError(f"Unsupported frequency: {frequency}")
    if frequency == "annual" and len(value) == 4:
        value += "-01-01"
    if frequency == "monthly" and len(value) == 7:
        value += "-01"
    if frequency == "quarterly" and len(value) == 7 and value[4:6] == "-Q":
        value = f"{value[:4]}-{(int(value[-1]) - 1) * 3 + 1:02d}-01"
    d = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if frequency == "hourly":
        if d.tzinfo is None:
            raise ValueError("Hourly periods require an explicit timezone")
        d = d.astimezone(timezone.utc)
        # An hourly series may be anchored at :30 UTC (e.g. local-hour data
        # in a half-hour timezone). Preserve the anchor; Store checks cadence.
        if d.second or d.microsecond:
            raise ValueError("Hourly periods require minute-aligned timestamps")
        return d.isoformat(timespec="seconds")
    if d.tzinfo is not None:
        raise ValueError(
            "Non-hourly periods must be date labels, not timezone-aware instants"
        )
    if d.time().isoformat() != "00:00:00":
        raise ValueError("Non-hourly periods require date-only/midnight labels")
    if frequency in ("monthly", "quarterly", "annual") and d.day != 1:
        raise ValueError("Calendar periods must use their first day")
    if frequency == "quarterly" and d.month not in (1, 4, 7, 10):
        raise ValueError("Quarter must start in January, April, July or October")
    if frequency == "annual" and d.month != 1:
        raise ValueError("Annual periods start January 1")
    return d.date().isoformat()


def shift(value, frequency, steps=1):
    d = datetime.fromisoformat(value)
    if frequency in ("hourly", "daily", "weekly"):
        d += timedelta(
            hours=steps * {"hourly": 1, "daily": 24, "weekly": 168}[frequency]
        )
    else:
        months = steps * {"monthly": 1, "quarterly": 3, "annual": 12}[frequency]
        year, month = divmod(d.year * 12 + d.month - 1 + months, 12)
        d = d.replace(year=year, month=month + 1)
    return (
        d.isoformat(timespec="seconds")
        if frequency == "hourly"
        else d.date().isoformat()
    )


def prior_year(value, frequency, years=1):
    # Weekly comparisons use 52 weeks (364 days), explicitly labelled in API metadata.
    if frequency == "weekly":
        return shift(value, frequency, -52 * years)
    d = datetime.fromisoformat(value)
    try:
        d = d.replace(year=d.year - years)
    except ValueError:  # February 29 has no exact prior-year counterpart.
        return None
    return (
        d.isoformat(timespec="seconds")
        if frequency == "hourly"
        else d.date().isoformat()
    )
