"""Calendar anniversaries and YYYY-MM month arithmetic."""

from datetime import timedelta


def shift_year(day, years):
    """Calendar anniversary, mapping February 29 to February 28 in common years."""
    try:
        return day.replace(year=day.year - years)
    except ValueError:
        return day.replace(year=day.year - years, day=28)


def weekly_anniversary(day, years):
    """Closest date on the source weekday to the prior calendar anniversary."""
    anchor = shift_year(day, years)
    offset = (day.weekday() - anchor.weekday() + 3) % 7 - 3
    return anchor + timedelta(days=offset)


def add_months(month, count):
    year, index = divmod(int(month[:4]) * 12 + int(month[5:7]) - 1 + count, 12)
    return f"{year:04d}-{index + 1:02d}"


def month_range(first, last):
    """Every month from first to last, both included."""
    months = []
    while first <= last:
        months.append(first)
        first = add_months(first, 1)
    return months
