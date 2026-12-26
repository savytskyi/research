"""Map consolidated US GAAP facts to a company's fiscal reporting periods."""

from collections import defaultdict
from datetime import date, timedelta

DAY = timedelta(days=1)
FORMS = {"10-K", "10-K/A", "10-Q", "10-Q/A"}

# Ordered aliases for equivalent consolidated line items. Work in the listing's
# reporting currency, never in the first unit encountered in Company Facts.
FLOWS = {
    "revenue": (
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "SalesRevenueNet",
        "Revenues",
        # Totals that banks and utilities report instead.
        "RevenuesNetOfInterestExpense",
        "RegulatedAndUnregulatedOperatingRevenue",
    ),
    "cost_of_revenue": (
        "CostOfRevenue",
        "CostOfGoodsAndServicesSold",
        "CostOfGoodsSold",
    ),
    "gross_profit": ("GrossProfit",),
    "operating_income": ("OperatingIncomeLoss",),
    "pretax_income": (
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
    ),
    "income_tax": ("IncomeTaxExpenseBenefit",),
    "net_income": ("AttributableProfit",),
    "operating_cash_flow": ("NetCashProvidedByUsedInOperatingActivities",),
    "investing_cash_flow": ("NetCashProvidedByUsedInInvestingActivities",),
    "financing_cash_flow": ("NetCashProvidedByUsedInFinancingActivities",),
    "capex": ("PaymentsToAcquirePropertyPlantAndEquipment",),
    "depreciation": (
        "DepreciationDepletionAndAmortization",
        "DepreciationAmortizationAndOther",
        "DepreciationDepletionAndAmortizationPropertyPlantAndEquipment",
        "Depreciation",
    ),
    "dividends_paid": ("PaymentsOfDividendsCommonStock", "PaymentsOfDividends"),
    "repurchases": (
        "PaymentsForRepurchaseOfCommonStock",
        "PaymentsForRepurchaseOfEquity",
    ),
}
BALANCE = {
    "cash": ("CashAndCashEquivalentsAtCarryingValue",),
    "short_term_investments": (
        "ShortTermInvestments",
        "MarketableSecuritiesCurrent",
        "AvailableForSaleSecuritiesCurrent",
    ),
    "assets": ("Assets",),
    "current_assets": ("AssetsCurrent",),
    "receivables": ("AccountsReceivableNetCurrent",),
    "inventory": ("InventoryNet",),
    "liabilities": ("Liabilities",),
    "current_liabilities": ("LiabilitiesCurrent",),
    "equity": ("StockholdersEquity",),
    "short_debt": ("ShortTermBorrowings", "CommercialPaper"),
    "long_debt": ("LongTermDebt",),
    "current_long_debt": (
        "LongTermDebtCurrent",
        "LongTermDebtAndFinanceLeaseObligationsCurrent",
    ),
    "noncurrent_long_debt": (
        "LongTermDebtNoncurrent",
        "LongTermDebtAndFinanceLeaseObligationsNoncurrent",
    ),
    "finance_leases": ("FinanceLeaseLiability",),
}


MINORITY_PROFIT = "NetIncomeLossAttributableToNoncontrollingInterest"
MINORITY_EQUITY = (
    "MinorityInterest",
    "RedeemableNoncontrollingInterestEquityCarryingAmount",
    "RedeemableNoncontrollingInterestEquityCommonCarryingAmount",
    "RedeemableNoncontrollingInterestEquityFairValue",
)
REDEEMABLE_PROFIT = "NetIncomeLossAttributableToRedeemableNoncontrollingInterest"
PREFERRED = "PreferredStockDividendsIncomeStatementImpact"
MINORITY_TAGS = {MINORITY_PROFIT, REDEEMABLE_PROFIT, *MINORITY_EQUITY}
PER_SHARE = (
    ("EarningsPerShareBasic", "WeightedAverageNumberOfSharesOutstandingBasic"),
    ("EarningsPerShareDiluted", "WeightedAverageNumberOfDilutedSharesOutstanding"),
    (
        "EarningsPerShareBasicAndDiluted",
        "WeightedAverageNumberOfShareOutstandingBasicAndDiluted",
    ),
)


def no_minority_equity(filing, start, end):
    """Whether a filing's balance sheets rule out minority owners in a period."""

    def balance(tag, day):
        return filing.get((tag, None, day))

    opening = (date.fromisoformat(start) - DAY).isoformat()
    proven = set()
    for day in {when for _, begun, when in filing if begun is None}:
        if not opening <= day <= end:
            continue
        minority = [balance(tag, day) for tag in MINORITY_EQUITY]
        if any(minority):
            return False
        parent = balance("StockholdersEquity", day)
        everyone = balance(
            "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
            day,
        )
        if None not in (parent, everyone) and parent != everyone:
            return False
        remainder = difference(
            balance("LiabilitiesAndStockholdersEquity", day),
            balance("Liabilities", day),
        )
        if minority[0] == 0 or parent is not None and parent in (everyone, remainder):
            proven.add(day)
    return end in proven


def common_earnings(filing, start, end):
    """Reported profit for common shares after preferred dividends, and its rounding."""
    available = filing.get(
        ("NetIncomeLossAvailableToCommonStockholdersBasic", start, end)
    )
    if available is not None:
        return available, 0
    for earnings, average in PER_SHARE:
        eps = filing.get((earnings, start, end))
        shares = filing.get((average, start, end))
        if eps is not None and shares:
            return eps * shares, 0.005 * shares
    return None


def shareholders_part(filing, start, end, profit):
    """Return the profit owned by the parent's shareholders and how it was checked."""
    minority = filing.get((MINORITY_PROFIT, start, end))
    redeemable = filing.get((REDEEMABLE_PROFIT, start, end))
    earned = common_earnings(filing, start, end)
    if minority is not None or redeemable:
        total = minority or 0
        if earned is None:
            return (None, "unknown") if redeemable else (profit - total, "unchecked")
        common, rounding = earned
        # The second tag can also hold payments to minority owners, so it only
        # explains a gap that remains after the tagged minority amount.
        preferred = [
            filing.get((tag, start, end)) or 0
            for tag in (PREFERRED, "PreferredStockDividendsAndOtherAdjustments")
        ]
        # Some filers exclude the redeemable part or tag losses with the opposite sign.
        for part in (total, total + (redeemable or 0), -total):
            gaps = [abs(profit - part - paid - common) for paid in (0, *preferred)]
            if min(gaps) <= rounding + 0.01 * abs(profit):
                return profit - part, "reversed" if part != total else "checked"
        return None, "contradicted"
    if no_minority_equity(filing, start, end):
        return profit, "checked"
    if earned is None:
        return None, "unknown"
    common, rounding = earned
    expected = common + (filing.get((PREFERRED, start, end)) or 0)
    # Small earnings per share cannot tell the two profits apart. If the filing never
    # mentions minority owners, allow for participating securities such as staff awards.
    mentioned = any(
        tag in MINORITY_TAGS and value for (tag, *_), value in filing.items()
    )
    coarsest, allowance = (0.01, 0.0005) if mentioned else (0.05, 0.01)
    gap = abs(profit - expected)
    if rounding <= coarsest * abs(profit) and gap <= rounding + allowance * abs(profit):
        return profit, "checked"
    return None, "unknown"


def attributable_profits(facts, currency):
    """Shareholders' profit where a filing tags only profit including minority interests.

    ProfitLoss counts only with proof from the same filing: a tagged minority amount to
    subtract, balance sheets without minority owners, or agreement with common earnings.
    """
    gaap = facts.get("us-gaap", {})
    units = dict.fromkeys(
        (
            "ProfitLoss",
            "NetIncomeLoss",
            "NetIncomeLossAvailableToCommonStockholdersBasic",
            PREFERRED,
            "PreferredStockDividendsAndOtherAdjustments",
            "StockholdersEquity",
            "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
            "LiabilitiesAndStockholdersEquity",
            "Liabilities",
            *MINORITY_TAGS,
        ),
        currency,
    )
    for earnings, average in PER_SHARE:
        units.update({earnings: f"{currency}/shares", average: "shares"})
    reported = defaultdict(dict)
    for tag, unit in units.items():
        for row in gaap.get(tag, {}).get("units", {}).get(unit, []):
            reported[row.get("accn")][tag, row.get("start"), row["end"]] = row["val"]

    profits = {}
    for accession, filing in reported.items():
        parts = {
            (start, end): shareholders_part(filing, start, end, profit)
            for (tag, start, end), profit in filing.items()
            if tag == "ProfitLoss"
            and start
            and ("NetIncomeLoss", start, end) not in filing
        }
        # Trust an unchecked subtraction only if the filing's checked ones hold.
        doubtful = {"reversed", "contradicted"} & {check for _, check in parts.values()}
        for (start, end), (profit, check) in parts.items():
            if profit is not None and not (check == "unchecked" and doubtful):
                profits[accession, start, end] = profit
    return profits


def fact_updates(facts, currency, accepted, flows=FLOWS):
    gaap = facts.get("us-gaap", {})
    units = {
        tag: currency for tags in (*flows.values(), *BALANCE.values()) for tag in tags
    }
    units.update(
        EarningsPerShareDiluted=f"{currency}/shares",
        WeightedAverageNumberOfDilutedSharesOutstanding="shares",
        CommonStockSharesOutstanding="shares",
        NetIncomeLoss=currency,
        ProfitLoss=currency,
    )
    profits = attributable_profits(facts, currency)
    updates = defaultdict(lambda: defaultdict(list))
    evidence = defaultdict(set)
    for tag, unit in units.items():
        for row in gaap.get(tag, {}).get("units", {}).get(unit, []):
            filed, accession = row.get("filed"), row.get("accn")
            if not filed or not accession or row.get("form") not in FORMS:
                continue
            if date.fromisoformat(filed) < date.fromisoformat(row["end"]):
                continue
            context = (row.get("start"), row["end"])
            if row["form"].endswith("/A"):
                evidence[filed, row["end"]].add(
                    (accession, tag, row.get("start") or "")
                )
            updates[filed][tag, context].append((accepted.get(accession), row["val"]))
            if tag == "NetIncomeLoss":
                profit = row["val"]
            elif tag == "ProfitLoss":
                profit = profits.get((accession, *context))
            else:
                continue
            if profit is not None:
                updates[filed]["AttributableProfit", context].append(
                    (accepted.get(accession), profit)
                )

    # File dates order vintages. Conflicting same-day observations need a
    # unique latest acceptance, or the context is unavailable at this cutoff.
    for changes in updates.values():
        for key, observations in changes.items():
            if all(timestamp for timestamp, _ in observations):
                latest = max(timestamp for timestamp, _ in observations)
                observations = [
                    (timestamp, val)
                    for timestamp, val in observations
                    if timestamp == latest
                ]
            values = {val for _, val in observations}
            changes[key] = values.pop() if len(values) == 1 else None
    index = {tag: {} for tag in (*units, WITHDRAWN_REVENUE)}
    return index, updates, evidence


def cover_shares(facts):
    """Shares outstanding on each filing's cover page, keyed by accession."""
    counts = defaultdict(set)
    tag = facts.get("dei", {}).get("EntityCommonStockSharesOutstanding", {})
    for row in tag.get("units", {}).get("shares", []):
        if row["val"] > 0:
            counts[row.get("accn")].add((row["end"], row["val"]))
    return {accn: next(iter(rows)) for accn, rows in counts.items() if len(rows) == 1}


def use_cover_shares(index, report, row):
    """Fill a share count missing from the balance sheet with the original cover page."""
    cover = report.get("cover_shares")
    if not cover or "shares" in row["metrics"]:
        return
    counted_on, shares = cover
    # The average count covers every class and split. A cover page that lists one
    # class or misstates its scale disagrees with it.
    averages = [
        val
        for (_, end), val in index[
            "WeightedAverageNumberOfDilutedSharesOutstanding"
        ].items()
        if end == report["end"] and val > 0
    ]
    if (
        averages
        and report["end"] <= counted_on <= report["filed"]
        and all(0.8 <= shares / average <= 1.25 for average in averages)
    ):
        row["metrics"]["shares"] = shares
        row["shares_basis_date"] = counted_on


WITHDRAWN_REVENUE = "WithdrawnRevenue"


def filings(submissions, older):
    company_filings, earnings, acceptance = {}, [], {}
    daily = defaultdict(list)
    for chunk in [*older, submissions["filings"]["recent"]]:
        accepted = chunk.get("acceptanceDateTime", [None] * len(chunk["form"]))
        columns = ("form", "reportDate", "filingDate", "accessionNumber", "items")
        for form, end, filed, accn, items, timestamp in zip(
            *(chunk[k] for k in columns), accepted, strict=True
        ):
            if form in FORMS:
                daily[filed].append(timestamp)
                if timestamp:
                    acceptance[accn] = timestamp
            if form in ("10-K", "10-Q") and end and filed:
                row = company_filings.get(end)
                if row is None or filed < row["filed"]:
                    company_filings[end] = dict(
                        form=form, end=end, filed=filed, accession=accn
                    )
            elif form == "8-K" and end and "2.02" in items.split(","):
                earnings.append((end, filed, accn, timestamp))
    # A vintage combines every statement filed that day, so it waits for the last one.
    accepted_on = {day: max(times) for day, times in daily.items() if all(times)}
    return company_filings, earnings, acceptance, accepted_on


def fiscal_years(index, reports, revenue_tags=FLOWS["revenue"]):
    annual_starts = {}
    # Profit dates a year whose revenue uses a tag outside the reviewed list. A year
    # whose revenue was withdrawn by conflicting filings stays withdrawn.
    withdrawn = index.get(WITHDRAWN_REVENUE, {})
    for tag in ("ProfitLoss", "NetIncomeLoss", *reversed(revenue_tags)):
        for start, end in index[tag]:
            if tag not in revenue_tags and (start, end) in withdrawn:
                continue
            if start and end in reports and reports[end]["form"] == "10-K":
                if (
                    350
                    <= (date.fromisoformat(end) - date.fromisoformat(start)).days
                    <= 380
                ):
                    annual_starts[end] = start
    years = [(start, end) for end, start in sorted(annual_starts.items())]
    if years:
        # The current fiscal year has no 10-K yet.
        years.append(((date.fromisoformat(years[-1][1]) + DAY).isoformat(), None))
    return years


def value(index, tags, start, end):
    return next(
        (index[tag][start, end] for tag in tags if (start, end) in index[tag]), None
    )


def difference(left, right):
    return left - right if left is not None and right is not None else None


def fill_period(index, year_start, start, end, flows=FLOWS):
    def flow(tags):
        direct = value(index, tags, start, end)
        if direct is not None or year_start == start:
            return direct
        # Derive a standalone quarter from two year-to-date observations of the same tag.
        prior_end = (date.fromisoformat(start) - DAY).isoformat()
        for tag in tags:
            values = index[tag]
            derived = difference(
                values.get((year_start, end)), values.get((year_start, prior_end))
            )
            if derived is not None:
                return derived
        return None

    metrics = {key: flow(tags) for key, tags in flows.items()}
    profit = flow(("NetIncomeLoss", "ProfitLoss"))
    if profit != metrics["net_income"]:
        metrics["profit_including_minorities"] = profit
    metrics.update(
        {key: value(index, tags, None, end) for key, tags in BALANCE.items()}
    )
    eps_tag = ("EarningsPerShareDiluted",)
    eps = value(index, eps_tag, start, end)
    estimated_eps = False
    if eps is None and start != year_start and metrics["net_income"] is not None:
        # EPS is not additive. Infer quarterly weighted shares from two comparable
        # day-weighted share counts only when the filing supplies both.
        shares = index["WeightedAverageNumberOfDilutedSharesOutstanding"]
        prior_end = (date.fromisoformat(start) - DAY).isoformat()
        full, prior = shares.get((year_start, end)), shares.get((year_start, prior_end))
        days = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
        elapsed = (date.fromisoformat(start) - date.fromisoformat(year_start)).days
        if full and prior:
            implied = (full * (elapsed + days) - prior * elapsed) / days
            if (
                implied > 0
                and min(full, prior) * 0.85 <= implied <= max(full, prior) * 1.15
            ):
                eps, estimated_eps = round(metrics["net_income"] / implied, 2), True
    metrics["eps"] = eps
    metrics["shares"] = value(index, ("CommonStockSharesOutstanding",), None, end)
    metrics["free_cash_flow"] = difference(
        metrics["operating_cash_flow"], metrics["capex"]
    )
    if metrics["gross_profit"] is None:
        metrics["gross_profit"] = difference(
            metrics["revenue"], metrics["cost_of_revenue"]
        )
    long_debt = metrics["long_debt"]
    if (
        metrics["noncurrent_long_debt"] is not None
        and metrics["current_long_debt"] is not None
    ):
        long_debt = metrics["noncurrent_long_debt"] + metrics["current_long_debt"]
    metrics["debt"] = None
    if long_debt is not None:
        # Excludes operating leases and separately reported finance lease liabilities.
        metrics["debt"] = long_debt + (metrics["short_debt"] or 0)
    return {
        key: value for key, value in metrics.items() if value is not None
    }, estimated_eps


# A period needs at least one of these results to be a usable statement.
RESULTS = {"revenue", "net_income", "profit_including_minorities"}


def periods_at_cutoff(index, reports, flows=FLOWS):
    rows = {}
    years = fiscal_years(index, reports, flows["revenue"])
    for year_start, year_end in years:
        fiscal_year = int(year_end[:4]) if year_end else int(years[-2][1][:4]) + 1
        year_start_date = date.fromisoformat(year_start)
        latest = year_end or (year_start_date + timedelta(days=370)).isoformat()
        previous = year_start_date - DAY
        for end in sorted(
            day
            for day, report in reports.items()
            if year_start <= day <= latest
            and (report["form"] == "10-Q" or day == year_end)
        ):
            end_date = date.fromisoformat(end)
            elapsed = (end_date - year_start_date).days + 1
            quarter = round(elapsed / 91)
            if not 1 <= quarter <= 4 or abs(elapsed - quarter * 91) > 14:
                continue
            report = reports[end]
            if year_end == end:
                metrics, _ = fill_period(index, year_start, year_start, end, flows)
                if metrics.keys() & RESULTS:
                    rows["annual", end] = dict(
                        report,
                        frequency="annual",
                        start=year_start,
                        fiscal_year=fiscal_year,
                        quarter=None,
                        metrics=metrics,
                    )
            start = (previous + DAY).isoformat()
            if 75 <= (end_date - previous).days <= 110:
                metrics, estimated = fill_period(index, year_start, start, end, flows)
                if metrics.keys() & RESULTS:
                    rows["quarterly", end] = dict(
                        report,
                        frequency="quarterly",
                        start=start,
                        fiscal_year=fiscal_year,
                        quarter=quarter,
                        metrics=metrics,
                        estimated_eps=estimated,
                    )
            previous = end_date
    for row in rows.values():
        use_cover_shares(index, reports[row["end"]], row)
        row.pop("cover_shares", None)
    return rows


def earnings_event(report, earnings):
    # Match only an unambiguous Item 2.02 near the periodic filing.
    periodic_date = date.fromisoformat(report["filed"])
    earliest = (periodic_date - timedelta(days=14)).isoformat()
    latest = (periodic_date + timedelta(days=4)).isoformat()
    matches = [
        (day, filed, accn, accepted)
        for day, filed, accn, accepted in earnings
        if report["end"] < day <= report["filed"] and earliest <= day <= filed <= latest
    ]
    if len(matches) != 1:
        return {}
    day, filed, accn, accepted = matches[0]
    return dict(
        announced=day,
        earnings_filed=filed,
        earnings_accession=accn,
        earnings_accepted=accepted,
    )


# The tagged amount is the consolidated statement's revenue line in these reviewed
# 10-K filings, by the statement itself or because costs plus income add up to it.
TAX_INCLUSIVE_REVENUE_CIKS = {
    "1637459": "0001637459-26-000009",  # Kraft Heinz
    "878927": "0001193125-26-067161",  # Old Dominion Freight Line
    "91419": "0000091419-26-000050",  # J. M. Smucker
    "1086222": "0001086222-26-000022",  # Akamai
    "9389": "0001104659-26-017410",  # Ball
    "1374310": "0001628280-26-010013",  # Cboe
    "900075": "0001193125-26-405731",  # Copart
    "45012": "0000045012-26-000015",  # Halliburton
    "48465": "0000048465-26-000071",  # Hormel
    "52988": "0001628280-26-075495",  # Jacobs
    "728535": "0001437749-26-005294",  # J. B. Hunt
    "1513761": "0001104659-26-022067",  # Norwegian Cruise Line
    "109198": "0000109198-26-000008",  # TJX
    "1174922": "0001174922-26-000013",  # Wynn Resorts
}


def normalize(company_facts, submissions, older, currency):
    reports, earnings, accepted, accepted_on = filings(submissions, older)
    flows = FLOWS
    if str(company_facts.get("cik", "")).lstrip("0") in TAX_INCLUSIVE_REVENUE_CIKS:
        flows = dict(
            FLOWS,
            revenue=(
                *FLOWS["revenue"],
                "RevenueFromContractWithCustomerIncludingAssessedTax",
            ),
        )
    covers = cover_shares(company_facts["facts"])
    for report in reports.values():
        if cover := covers.get(report["accession"]):
            report["cover_shares"] = cover
    index, updates, evidence = fact_updates(
        company_facts["facts"], currency, accepted, flows
    )
    reports_by_date = defaultdict(list)
    for end, report in reports.items():
        reports_by_date[report["filed"]].append(end)

    # Rebuild the fiscal calendar and derived metrics using only the reports
    # and fact contexts that were public by each SEC filing date.
    visible_reports, previous, latest = {}, {}, {}
    vintages = defaultdict(list)
    for day in sorted(updates.keys() | reports_by_date.keys()):
        for (tag, context), val in updates.get(day, {}).items():
            if (
                tag == "ProfitLoss"
                and index[tag].get(context, val) != val
                and ("AttributableProfit", context) not in updates[day]
            ):
                # The shareholders' part of a restated total is unknown without proof.
                index["AttributableProfit"].pop(context, None)
            if val is None:
                index[tag].pop(context, None)
            else:
                index[tag][context] = val
            if tag in flows["revenue"]:
                if val is None:
                    index[WITHDRAWN_REVENUE][context] = tag
                else:
                    index[WITHDRAWN_REVENUE].pop(context, None)
        visible_reports.update(
            (end, reports[end]) for end in reports_by_date.get(day, ())
        )
        current = periods_at_cutoff(index, visible_reports, flows)
        for key, row in current.items():
            if row != previous.get(key):
                latest[key] = dict(row, available_on=day)
                if day in accepted_on:
                    latest[key]["accepted_at"] = accepted_on[day]
                vintages[key].append(
                    {
                        field: latest[key][field]
                        for field in (
                            "available_on",
                            "accepted_at",
                            "start",
                            "fiscal_year",
                            "quarter",
                            "metrics",
                            "shares_basis_date",
                            "estimated_eps",
                        )
                        if field in latest[key]
                    }
                )
                if sources := evidence.get((day, row["end"])):
                    vintages[key][-1]["amendments"] = sorted(sources)
        for key in previous.keys() - current.keys():
            vintages[key].append(dict(available_on=day, metrics=None))
        previous = current

    rows = []
    for key in sorted(latest, key=lambda key: (key[1], key[0])):
        row = dict(latest[key], vintages=vintages[key])
        if row["frequency"] == "quarterly":
            row.update(earnings_event(row, earnings))
        rows.append(row)
    return rows
