"""Import an ICE Futures Europe Commitments of Traders file that the operator downloaded."""

from datetime import date
from pathlib import Path
import re

from backend.collectors.cftc._sync import (
    ICE_START_YEAR,
    _latest_date,
    _position_dates,
    _read_ice_csv,
    extract_combined_market,
    extract_market,
    import_ice_cot,
)
from backend.recovery import RecoveryError

BRENT = "ICE Brent Crude Futures - ICE Futures Europe"


def read_year(content, cutoff):
    """(year, latest position date) of a yearly ICE file."""
    frame = _read_ice_csv(content)
    dates = _position_dates(frame)
    if frame.empty or dates.isna().any():
        raise ValueError("The file has no rows or has unreadable report dates.")
    if BRENT not in set(frame["Market_and_Exchange_Names"]):
        raise ValueError(
            "The file has no ICE Brent rows. Choose a yearly COTHist file from ICE."
        )
    years = set(dates.str[:4])
    if len(years) != 1:
        raise ValueError("The file must contain exactly one report year.")
    year = int(years.pop())
    if year < ICE_START_YEAR or dates.max() > cutoff:
        raise ValueError("The file contains dates outside the supported range.")
    return year, _latest_date(frame)


class IceCotAdapter:
    def __init__(self, spec):
        self.spec = spec

    def validate_period(self, period, today=None):
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", period) or not (
            f"{ICE_START_YEAR}-01" <= period <= (today or date.today()).isoformat()[:7]
        ):
            raise RecoveryError(
                "validation", "wrong_period", "Choose a report month in the file."
            )
        return period

    def report_name(self, period):
        return f"ICE Futures Europe Commitments of Traders · {period}"

    def stored(self, root, period):
        # The current year's file grows every week, so a later file can cover the same month.
        return []

    def ingest(self, root, task, upload, content, progress):
        root = Path(root)
        progress("parsing", "Reading ICE report dates and markets")
        try:
            year, latest = read_year(content, upload["uploaded_at"][:10])
        except (KeyError, RuntimeError, ValueError) as error:
            raise RecoveryError("parsing", "parse_failure", str(error)) from error
        if task["period"] != "auto" and task["period"][:4] != str(year):
            raise RecoveryError(
                "validation", "wrong_period", f"The file contains reports for {year}."
            )
        progress("publication", "Comparing with stored history and publishing")
        detail = import_ice_cot(year, content, self.spec["official_url"])
        extract_market("brent_ice")
        extract_combined_market("brent_ice_fo")
        from backend.markets.energy.sync import sync

        if sync(root, normalize_only=True, only_sources={"ICE"}):
            raise RecoveryError(
                "publication",
                "publication_failure",
                "The file was saved, but catalog publication failed. Retry the upload.",
            )
        from backend.analytics.assessment import work_queue as assessment_queue

        warnings = []
        try:
            assessment_queue.request(root, sources=["ice_cot"], run="recovery_upload")
        except OSError as error:
            warnings.append(f"Assessment refresh could not be queued: {error}")
        return {
            "message": f"Imported the {year} file. {detail}",
            "vintage": latest[:7],
            "latest_observation": latest,
            "warnings": warnings,
        }
