"""Scheduler entry point for the rotating equity options capture."""

from datetime import UTC, datetime
import json
import logging


from backend.markets.equities.catalog import load_catalog  # noqa: E402
from backend.markets.equities.sessions import us_equity_hours  # noqa: E402
from backend.markets.options.availability import CLOSED, availability_status
from backend.markets.options.values import NEW_YORK
from backend.common.paths import ROOT


def main(now=None):
    now = now or datetime.now(UTC)
    if availability_status(ROOT, now).get("expected_offline"):
        print(json.dumps(dict(status="not_due", reason=CLOSED)))
        return
    hours = us_equity_hours(now.astimezone(NEW_YORK).date())
    if not hours or not hours[0] <= now < hours[1]:
        print(json.dumps(dict(status="not_due", reason="US regular session is closed")))
        return

    from backend.markets.equities.option_chains import run

    logging.basicConfig(level=logging.INFO)
    print(
        json.dumps(
            run(ROOT, load_catalog(ROOT / "config/equities.json"), now=now), default=str
        )
    )


if __name__ == "__main__":
    main()
