"""Calendar-complete activity indicators. Counts are never fuel estimates."""

from calendar import monthrange
from datetime import date, timedelta
from types import SimpleNamespace


def indicators(points, frequency):
    values = {p.period: p.value for p in points}

    def pct(value, baseline):
        return (
            (value / baseline - 1) * 100
            if value is not None and baseline is not None and baseline > 0
            else None
        )

    def prior(d, n):
        if frequency == "weekly":
            return (d - timedelta(weeks=52 * n)).isoformat()
        try:
            return d.replace(year=d.year - n).isoformat()
        except ValueError:
            return ""

    def average(d, n):
        window = [values.get((d - timedelta(days=i)).isoformat()) for i in range(n)]
        return sum(window) / n if all(v is not None for v in window) else None

    daily = []
    for p in points:
        d = date.fromisoformat(p.period)
        history = [values.get(prior(d, n)) for n in range(1, 6)]
        normal = (
            sum(history) / 5
            if frequency != "annual" and all(v is not None for v in history)
            else None
        )
        if frequency == "weekly":
            try:
                baseline_date = date.fromisocalendar(
                    2019, d.isocalendar().week, d.isoweekday()
                ).isoformat()
            except ValueError:  # 2019 has no ISO week 53.
                baseline_date = ""
        else:
            baseline_date = (
                d.replace(year=2019).isoformat()
                if not (d.month == 2 and d.day == 29)
                else ""
            )
        base = values.get(baseline_date)
        previous = (d - timedelta(days=7 if frequency == "weekly" else 1)).isoformat()
        if frequency == "monthly":
            previous = (d.replace(day=1) - timedelta(days=1)).replace(day=1).isoformat()
        elif frequency == "annual":
            previous = prior(d, 1)
        daily.append(
            dict(
                date=p.period,
                value=p.value,
                average7=average(d, 7) if frequency == "daily" else None,
                change=pct(p.value, values.get(previous)),
                weekly_change=pct(average(d, 7), average(d - timedelta(days=7), 7))
                if frequency == "daily"
                else None,
                average30=average(d, 30) if frequency == "daily" else None,
                yoy=pct(p.value, values.get(prior(d, 1))),
                normal=normal,
                versus_normal=pct(p.value, normal),
                versus2019=pct(p.value, base) if d.year > 2019 else None,
            )
        )
    aggregates = {}
    if frequency == "daily" and points:
        groups = {"weekly": {}, "monthly": {}}
        d = date.fromisoformat(min(values))
        last = date.fromisoformat(max(values))
        while d <= last:
            groups["weekly"][(d - timedelta(days=d.weekday())).isoformat()] = 7
            groups["monthly"][d.replace(day=1).isoformat()] = monthrange(
                d.year, d.month
            )[1]
            d += timedelta(days=1)
        for name, periods in groups.items():
            aggregates[name] = []
            for start, expected in sorted(periods.items()):
                d = date.fromisoformat(start)
                window = [
                    values.get((d + timedelta(days=i)).isoformat())
                    for i in range(expected)
                ]
                reported = sum(v is not None for v in window)
                aggregates[name].append(
                    dict(
                        date=start,
                        value=sum(window) if reported == expected else None,
                        observed_subtotal=sum(v for v in window if v is not None),
                        reported_days=reported,
                        expected_days=expected,
                        completeness=reported / expected,
                    )
                )
            stats = indicators(
                [
                    SimpleNamespace(period=r["date"], value=r["value"])
                    for r in aggregates[name]
                ],
                name,
            )["points"]
            for row, stat in zip(aggregates[name], stats):
                row.update(
                    change=stat["change"],
                    yoy=stat["yoy"],
                    normal=stat["normal"],
                    versus_normal=stat["versus_normal"],
                )
    return dict(
        frequency=frequency,
        points=daily,
        aggregates=aggregates,
        interpretation="Observed activity and descriptive calculations; no estimated jet fuel consumption.",
        yoy_method="52-week comparison"
        if frequency == "weekly"
        else "same calendar period",
        seasonal_method="Same period in all five prior years; includes pandemic years; missing baseline stays null",
    )
