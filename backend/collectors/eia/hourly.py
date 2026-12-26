"""EIA hourly generation series identity and publisher period validation."""

from datetime import datetime, timezone

SERIES = "EIA930.US48.NG.H"
UNIT = "megawatthours"
DATASET = "us_gas_fired_net_generation_hourly"


def parse_hour(text):
    """EIA hourly API keys identify the end of each UTC interval."""
    if not isinstance(text, str) or len(text) != 13:
        return None
    try:
        hour = datetime.fromisoformat(text)
    except ValueError:
        return None
    if text != hour.isoformat(timespec="hours"):
        return None
    return hour.replace(tzinfo=timezone.utc)
