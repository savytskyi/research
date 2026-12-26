"""Globex exceptions verified for the retained June–December 2026 archive.

Intervals use Chicago local time and the archive's civil session label.
A holiday can assign two civil sessions to the next exchange trade date.
The core does not use this module: installed Market Depth plugins import it.
"""

from datetime import date

EQUITIES_AND_RATES = {"ES", "MES", "NQ", "MNQ", "ZN"}
ENERGY_AND_METALS = {
    "CL",
    "MCL",
    "NG",
    "MNG",
    "RB",
    "HO",
    "BZ",
    "GC",
    "MGC",
    "SI",
    "HG",
}
GRAINS = {"ZC", "ZW", "ZM"}

# CME Globex holiday calendar, cross-checked against the published broker
# schedules linked in docs/market-depth.md. Minutes since Chicago midnight.
# None means that the product group is outside the verified exceptions.
EXCEPTIONS = {
    date(2026, 7, 3): (720, 720, ()),
    date(2026, 9, 7): (720, 810, ()),
    date(2026, 11, 26): (720, 810, ()),
    date(2026, 11, 27): (735, 825, ((0, 510, 0, 725),)),
}


def exception_hours(day, exchange, root):
    """Return civil-date offsets and minute bounds, or None when unverified."""
    hours = EXCEPTIONS.get(day)
    if hours is None:
        return None
    if exchange == "CBOT" and root in GRAINS:
        return hours[2]
    if exchange in ("CME", "CBOT") and root in EQUITIES_AND_RATES:
        return ((-1, 1020, 0, hours[0]),)
    if exchange in ("NYMEX", "COMEX") and root in ENERGY_AND_METALS:
        return ((-1, 1020, 0, hours[1]),)
    return None
