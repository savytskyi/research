"""Dividend and split history published by the pilot companies."""

from datetime import date, datetime
from io import BytesIO
import re

from bs4 import BeautifulSoup
from openpyxl import load_workbook


def calendar_date(value):
    if isinstance(value, datetime):
        return value.date().isoformat()
    if not isinstance(value, str):
        raise ValueError(f"Unrecognized investor relations date {value!r}")
    value = re.sub(r"\s*,\s*", ", ", value.strip().rstrip("*")).replace("Sept ", "Sep ")
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            continue
    raise ValueError(f"Unrecognized investor relations date {value!r}")


def table_rows(html, first_column, second_column):
    for table in BeautifulSoup(html, "html.parser").find_all("table"):
        rows = [
            [cell.get_text(" ", strip=True) for cell in row.find_all(["td", "th"])]
            for row in table.find_all("tr")
        ]
        if rows and rows[0][:2] == [first_column, second_column]:
            return [row for row in rows[1:] if row]
    raise ValueError(
        f"Missing investor relations table with {first_column!r} and {second_column!r}"
    )


def split_date(row):
    """First split-basis trading day, not the share distribution date."""
    if (
        row.get("effective_date")
        and row.get("ex_date")
        and row["effective_date"] != row["ex_date"]
    ):
        return None
    effective = row.get("effective_date") or row.get("ex_date")
    if not effective and row.get("date_basis") == "Split-adjusted trading":
        effective = row.get("date")
    try:
        return date.fromisoformat(effective)
    except (TypeError, ValueError):
        return None


def split_ratio(value):
    try:
        new, old = map(int, value.split(":"))
        return (new, old) if min(new, old) > 0 and new != old else None
    except (AttributeError, ValueError):
        return None


APPLE_DIVIDENDS = "https://investor.apple.com/dividend-history/default.aspx"
MICROSOFT_DIVIDENDS = "https://cdn-dynmedia-1.microsoft.com/is/content/microsoftcorp/Microsofts-Dividend-History"


def action_details(row):
    # Recover the amount convention for issuer records saved before it was explicit.
    if row["kind"] == "dividend" and row.get("source") in (
        APPLE_DIVIDENDS,
        MICROSOFT_DIVIDENDS,
    ):
        return {"amount_basis": "unadjusted", **row}
    return row


def apple_actions(html):
    actions = []
    for declared, record, payable, amount, description in table_rows(
        html, "Declared", "Record"
    ):
        row = dict(
            date=calendar_date(payable),
            declared=calendar_date(declared),
            record=calendar_date(record),
        )
        if "Stock Split" in description:
            ratio = description.split()[0].replace("-for-", ":")
            actions.append(
                dict(
                    row, kind="split", ratio=ratio, date_basis="Split-adjusted trading"
                )
            )
        else:
            actions.append(
                dict(
                    row,
                    kind="dividend",
                    amount=float(amount.replace("$", "")),
                    amount_basis="unadjusted",
                    description=description,
                )
            )
    return actions


def microsoft_dividends(content):
    book = load_workbook(BytesIO(content), read_only=True, data_only=True)
    actions = []
    try:
        for name in ("Quarterly Dividend", "Yearly Dividend", "Special Dividend"):
            rows = iter(book[name].values)
            if next(rows, ())[:6] != (
                "Dividend Period",
                "Amount",
                "Announcement Date",
                "Ex-Dividend Date",
                "Record Date",
                "Payable Date",
            ):
                raise ValueError("Microsoft dividend workbook columns changed")
            for period, amount, declared, ex_date, record, payable, *_ in rows:
                if period and isinstance(amount, (int, float)):
                    actions.append(
                        dict(
                            kind="dividend",
                            date=calendar_date(payable),
                            declared=calendar_date(declared),
                            ex_date=calendar_date(ex_date),
                            record=calendar_date(record),
                            amount=amount,
                            amount_basis="unadjusted",
                            description=name,
                        )
                    )
    finally:
        book.close()
    return actions


def microsoft_splits(html):
    actions = []
    for payable, ratio, _, after, *_ in table_rows(
        html, "Payable Date", "Type of Split*"
    ):
        distribution = calendar_date(payable)
        # The issuer's Closing Price After column identifies the first new-basis session.
        match = re.search(r"\(([^()]+)\)\s*$", after)
        actions.append(
            dict(
                kind="split",
                date=distribution,
                ratio=re.sub(r"\s+for\s+", ":", ratio),
                date_basis="Share distribution",
                effective_date=calendar_date(f"{match[1]}, {distribution[:4]}")
                if match
                else None,
            )
        )
    return actions
