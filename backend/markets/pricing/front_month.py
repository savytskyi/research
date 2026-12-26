"""A front rank requires a known preceding scheduled delivery and its expiry."""

from datetime import date, timedelta

GRAIN_MONTHS = {symbol: (3, 5, 7, 9, 12) for symbol in ("ZC", "ZW")}
GRAIN_MONTHS["ZS"] = (1, 3, 5, 7, 8, 9, 11)
MONTHLY = tuple(range(1, 13))


def previous_delivery(month, listed=MONTHLY):
    year, number = int(month[:4]), int(month[5:7])
    prior = [n for n in listed if n < number]
    return (
        f"{year:04d}-{prior[-1]:02d}" if prior else f"{year - 1:04d}-{listed[-1]:02d}"
    )


def front_is_proven(front, by_month, session, listed=MONTHLY):
    month = front["delivery_month"]
    before = by_month.get(previous_delivery(month, listed))
    return (
        int(month[5:7]) in listed
        and before is not None
        and before["expiration_date"] < session <= front["expiration_date"]
    )


def daily_front(product, rows, *, estimate_first=False):
    """Select unadjusted daily front rows, preserving missing front bars and revisions."""
    listed = GRAIN_MONTHS.get(product, MONTHLY)
    by_month, prices = {}, {}
    for row in rows:
        digits = row["delivery_month"].replace("-", "")
        month = f"{digits[:4]}-{digits[4:6]}"
        expiry = row["expiration_date"].replace("-", "")
        contract = dict(
            row,
            delivery_month=month,
            expiration_date=f"{expiry[:4]}-{expiry[4:6]}-{expiry[6:8]}",
        )
        by_month[month] = contract
        prices[row["session_date"], row["contract_id"]] = row
    ordered = sorted(by_month.values(), key=lambda row: row["delivery_month"])
    sessions = sorted({row["session_date"] for row in rows})
    bars, missing = [], []
    revisions = 0
    for session in sessions:
        front = next(
            (row for row in ordered if row["expiration_date"] >= session), None
        )
        if front is None:
            continue
        proven = front_is_proven(front, by_month, session, listed)
        if not proven and estimate_first and listed == MONTHLY and front is ordered[0]:
            start = date.fromisoformat(front["expiration_date"]) - timedelta(days=35)
            proven = session > start.isoformat()
        if not proven:
            continue
        row = prices.get((session, front["contract_id"]))
        if row is None or row["close"] is None:
            if bars:
                missing.append(session)
            continue
        revisions += (row.get("revisions") or 0) > 0
        bars.append(
            dict(
                t=f"{session}T00:00:00.000Z",
                o=row["open"],
                h=row["high"],
                l=row["low"],
                c=row["close"],
                v=row["volume"],
                contract=row["contract_id"],
            )
        )
    return dict(
        bars=bars,
        coverageStart=bars[0]["t"][:10] if bars else None,
        missingFrontBars=missing,
        revisedBars=revisions,
    )
