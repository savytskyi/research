"""Latest FMP trade prices for research valuation, independent of price history."""

from datetime import UTC, datetime, timedelta
import json
from zoneinfo import ZoneInfo

PATH = "state/equity_research_quotes.json"
MAX_AGE = timedelta(days=5)
ZONE = ZoneInfo("America/New_York")


def read_snapshot(root):
    try:
        return json.loads((root / PATH).read_text())
    except (OSError, ValueError):
        return {}


def latest_quotes(root, now=None):
    now = now or datetime.now(UTC)
    return {
        key: {"basis": "unadjusted", **row} if row.get("provider") == "fmp" else row
        for key, row in read_snapshot(root).get("quotes", {}).items()
        if now - MAX_AGE <= datetime.fromisoformat(row["at"]) <= now
    }


def archive_basis(basis, observed_at):
    if isinstance(observed_at, str):
        observed_at = datetime.fromisoformat(observed_at)
    return dict(basis=basis, basis_date=observed_at.astimezone(ZONE).date().isoformat())


def archived_prices(con, now):
    """Reuse recent archived daily closes without requesting historical data."""
    rows = con.execute(
        """
        SELECT instrument_id, session_date, close, provider, basis, observed_at FROM equity_latest_bars
        WHERE interval = '1d' AND origin = 'historical' AND basis = 'split_adjusted'
          AND observed_at <= ? AND session_date BETWEEN ? AND ?
        QUALIFY row_number() OVER (PARTITION BY instrument_id ORDER BY session_date DESC,
            CASE provider WHEN 'ibkr' THEN 0 WHEN 'fmp' THEN 1 ELSE 2 END,
            observed_at DESC, revision_id DESC) = 1
    """,
        [now, (now - MAX_AGE).astimezone(ZONE).date(), now.astimezone(ZONE).date()],
    ).fetchall()
    return {
        key: dict(
            date=day.isoformat(),
            close=close,
            provider=provider,
            **archive_basis(basis, seen),
        )
        for key, day, close, provider, basis, seen in rows
    }


def refresh_quotes(root, catalog, research_ids, now):
    from backend.common.common import atomic_write_json
    from .feeds import configured_feeds
    from .providers import Unavailable, number

    path = root / PATH
    previous = read_snapshot(root)
    if previous.get("checked_at") and now - datetime.fromisoformat(
        previous["checked_at"]
    ) < timedelta(hours=20):
        return
    feed = configured_feeds(root, ("fmp",), interactive=True).get("fmp")
    if not feed:
        return
    symbols = {
        item.references["fmp"].value: key
        for key in research_ids
        if (item := catalog[key]).references.get("fmp")
    }
    quotes = latest_quotes(root, now)
    updated = 0
    error = None
    batch = sorted(symbols)
    try:
        for index in range(0, len(batch), 100):
            for row in feed.batch_quotes(batch[index : index + 100]):
                key = symbols.get(row.get("symbol"))
                price = number(row.get("price"))
                stamp = number(row.get("timestamp"))
                if not key or not price or price <= 0 or stamp is None:
                    continue
                try:
                    at = datetime.fromtimestamp(stamp, UTC)
                except (ValueError, OverflowError, OSError):
                    continue
                if now - MAX_AGE <= at <= now and at.isoformat() >= quotes.get(
                    key, {}
                ).get("at", ""):
                    quotes[key] = dict(
                        at=at.isoformat(),
                        date=at.astimezone(ZONE).date().isoformat(),
                        close=price,
                        provider="fmp",
                        basis="unadjusted",
                    )
                    updated += 1
    except Unavailable as exc:
        error = str(exc)
    atomic_write_json(
        dict(checked_at=now.isoformat(), quotes=quotes, updated=updated, error=error),
        path,
    )
