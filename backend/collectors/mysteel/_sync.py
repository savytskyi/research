"""Resumable public archive discovery and incremental weekly inventory upserts."""

from datetime import datetime, timezone
import logging
import time

import pandas as pd
import requests

from backend.common.common import (
    DATA,
    STATE,
    atomic_write_json,
    load_json,
    merge_revisions,
    sha256_bytes,
    utc_now,
)
from backend.storage.system import append_run_log
from backend.storage.path_io import (
    atomic_write_bytes,
    atomic_write_csv,
    data_digest,
    read_csv_if_exists,
)
from backend.common.http import get, retain_html_evidence
from backend.collectors.mysteel.parser import (
    PARSER_VERSION,
    TITLE,
    listing,
    parse_article,
    reference_date,
)
from backend.collectors.mysteel.analytics import snapshot

ARCHIVE = "https://www.mysteel.com/oilchem/article/b2xsbp/"
LANDING = "https://www.mysteel.com/oilchem/zhuyingcpy/"
UA = "Mozilla/5.0 (compatible; OilMarketResearch/1.0; public weekly data collector)"
LOG = logging.getLogger("mysteel")


# Answers that refuse access. Repeating the request would not be appropriate.
REFUSED = (401, 403, 451)


class AccessRestrictedError(RuntimeError):
    pass


class ArticleRefusedError(AccessRestrictedError):
    """The publisher refused one URL. It is not requested again."""


def valid_cache(content):
    """True for saved source HTML: markup carrying the inventory title (the CSV's title column carries it too)."""
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return text.lstrip("\ufeff \t\r\n").startswith("<") and TITLE in text


class Fetcher:
    def __init__(self, raw_dir):
        self.raw_dir, self.last_request = raw_dir, 0
        self.upstream_fetches = 0
        self.last_upstream_success_at = None

    def cached(self, url):
        """Saved public HTML for ``url``, or None when absent or not a saved inventory page.

        A cache file that is not the source page (e.g. overwritten by an earlier bug) is never
        archived as evidence or parsed; the article is fetched again instead."""
        path = self.raw_dir / (sha256_bytes(url.encode()) + ".html")
        if not path.exists():
            return None
        content = path.read_bytes()
        if not valid_cache(content):
            LOG.warning(
                "Mysteel cache for %s is not a saved inventory page; ignored", url
            )
            return None
        retain_html_evidence(self.raw_dir, url, content)
        return content.decode("utf-8")

    def __call__(self, url, ttl_hours=6):
        path = self.raw_dir / (sha256_bytes(url.encode()) + ".html")
        if path.exists() and time.time() - path.stat().st_mtime < ttl_hours * 3600:
            saved = self.cached(url)
            if saved is not None:
                return saved
        time.sleep(max(0, 1.25 - (time.monotonic() - self.last_request)))
        try:
            response = get(url, timeout=30, retries=3, user_agent=UA)
        except requests.HTTPError as error:
            status = error.response.status_code if error.response is not None else None
            if status in REFUSED:
                raise ArticleRefusedError(
                    f"Mysteel refused {url} (HTTP {status})"
                ) from None
            raise
        finally:
            self.last_request = time.monotonic()
        response.encoding = response.apparent_encoding
        html = response.text
        if "captcha" in response.url.lower() or "<title>安全验证</title>" in html:
            raise AccessRestrictedError(
                f"Mysteel CAPTCHA/security verification blocked {url}; no bypass attempted"
            )
        # Never cache an error/challenge as successful source evidence.
        if TITLE not in html:
            raise ValueError(
                f"Expected inventory content absent (access restriction or changed page): {url}"
            )
        if path.exists() and valid_cache(path.read_bytes()):
            retain_html_evidence(self.raw_dir, url, path.read_bytes())
        stamp = utc_now()
        retain_html_evidence(self.raw_dir, url, html.encode("utf-8"), stamp)
        atomic_write_bytes(path, html.encode("utf-8"))
        self.upstream_fetches += 1
        self.last_upstream_success_at = stamp
        return html


def sync(full=False, *, data_dir=DATA, state_dir=STATE, fetch=None):
    clean_dir = data_dir / "clean" / "mysteel"
    path = clean_dir / "china_products_weekly.csv"
    state_path = state_dir / "mysteel_manifest.json"
    old = read_csv_if_exists(path)
    state = load_json(state_path) if state_path.exists() else {}
    fetch = fetch or Fetcher(data_dir / "raw" / "mysteel")
    if isinstance(fetch, Fetcher):
        # Migrate all known legacy evidence, even articles skipped by this run.
        # (Its own variable: reusing `path` here once sent the merged CSV over an article's HTML cache.)
        for url in state.get("articles", {}):
            evidence = fetch.raw_dir / (sha256_bytes(url.encode()) + ".html")
            if evidence.exists() and valid_cache(evidence.read_bytes()):
                retain_html_evidence(fetch.raw_dir, url, evidence.read_bytes())
    before = len(old)
    counts = dict(discovered=0, parsed=0, inserted=0, updated=0, skipped=0, failed=0)
    now = datetime.now(timezone.utc)
    previous_archive = (
        datetime.fromisoformat(state["archive_checked_at"])
        if state.get("archive_checked_at")
        else None
    )
    parser_changed = state.get("parser_version") != PARSER_VERSION or any(
        info.get("parser_version") != PARSER_VERSION
        for info in state.get("articles", {}).values()
        if info.get("status") == "parsed"
    )
    backfill = (
        full
        or parser_changed
        or old.empty
        or previous_archive is None
        or (now - previous_archive).days >= 30
    )
    cutoff = (
        None
        if backfill
        else (pd.Timestamp(old.period.max()) - pd.Timedelta(days=70)).strftime(
            "%Y-%m-%d"
        )
    )
    articles, visited, errors = {}, set(), []
    article_failures = []  # (period, message, access_restricted)
    url = ARCHIVE
    archive_complete = False
    access_blocked = False
    while url:
        if url in visited or len(visited) >= 100:
            errors.append(f"Archive pagination loop/limit at {url}")
            break
        visited.add(url)
        try:
            found, next_url = listing(fetch(url, 0 if full else 6), url)
            if not found:
                raise ValueError("No matching weekly titles on archive page")
            articles.update(found)
            print(
                f"Mysteel archive: {url} — {len(found)} matching articles", flush=True
            )
            dates = []
            for title in found.values():
                try:
                    dates.append(reference_date(title, ""))
                except ValueError:
                    pass
            if cutoff and dates and max(dates) < cutoff:
                break
            if next_url is None:
                archive_complete = True
            url = next_url
        except Exception as exc:
            access_blocked = isinstance(exc, AccessRestrictedError)
            errors.append(f"Archive {url}: {exc}")
            break
    counts["discovered"] = len(articles)
    stored_periods = set(old.period) if not old.empty else set()
    new_rows = []
    manifest = state.get("articles", {})
    if parser_changed:
        # Parser upgrades also repair saved history when live discovery is blocked.
        # This reads evidence already on disk; it never bypasses an access challenge.
        for info in manifest.values():
            if info.get("status") == "parsed":
                info.update(status="pending", reparse_saved=True)
    for article_url, title in articles.items():
        try:
            period = reference_date(title, "")
        except ValueError:
            period = "unknown"
        prior = manifest.get(article_url, {})
        # Backfills reuse old parsed articles, while the recent window is rechecked.
        recent = (
            old.empty
            or period == "unknown"
            or period
            >= (pd.Timestamp(old.period.max()) - pd.Timedelta(days=70)).strftime(
                "%Y-%m-%d"
            )
        )
        already_stored = not old.empty and period in stored_periods
        if (
            not full
            and not parser_changed
            and prior.get("status") == "parsed"
            and already_stored
            and not recent
        ):
            counts["skipped"] += 1
            continue
        if (
            cutoff
            and already_stored
            and period != "unknown"
            and period < cutoff
            and prior.get("status") == "parsed"
        ):
            counts["skipped"] += 1
            continue
        if prior.get("status") == "refused":
            # The gap stays visible in every run, without another request.
            counts["skipped"] += 1
            message = f"Article URL={article_url} title={title} date={period}: refused by the publisher earlier"
            errors.append(message)
            article_failures.append((period, message, False))
            continue
        # Persist failed article URLs for retry, including on incremental runs.
        manifest[article_url] = dict(
            title=title,
            period=period,
            status="pending",
            retry_failed=prior.get("status") == "failed",
            reparse_saved=prior.get("reparse_saved", False),
        )
    pending = {
        u: v
        for u, v in manifest.items()
        if v.get("status") not in ("parsed", "refused")
    }
    for article_url, info in sorted(
        pending.items(), key=lambda item: (item[1].get("period", ""), item[0])
    ):
        title, period = info["title"], info.get("period", "unknown")
        try:
            ttl = (
                0
                if full or info.get("retry_failed") or info.get("status") == "failed"
                else 6
                if recent_period(period, old)
                else 24 * 365
            )
            saved = (
                fetch.cached(article_url)
                if info.get("reparse_saved") and not full and hasattr(fetch, "cached")
                else None
            )
            if saved is None and access_blocked:
                break  # Leave pending work queued; stop requests after a challenge.
            row = parse_article(
                saved if saved is not None else fetch(article_url, ttl), article_url
            )
            row["combined_inventory_tonnes"] = (
                row["gasoline_inventory_tonnes"] + row["diesel_inventory_tonnes"]
            )
            new_rows.append(row)
            counts["parsed"] += 1
            if counts["parsed"] % 20 == 0:
                print(
                    f"Mysteel parsed {counts['parsed']}/{len(pending)} articles",
                    flush=True,
                )
            manifest[article_url] = dict(
                title=title,
                period=row["period"],
                status="parsed",
                parser_version=PARSER_VERSION,
            )
        except Exception as exc:
            counts["failed"] += 1
            message = f"Article URL={article_url} title={title} date={period}: {exc}"
            LOG.warning(message)
            errors.append(message)
            article_failures.append(
                (period, message, isinstance(exc, AccessRestrictedError))
            )
            manifest[article_url]["status"] = (
                "refused" if isinstance(exc, ArticleRefusedError) else "failed"
            )
            if isinstance(exc, AccessRestrictedError):
                access_blocked = True
                break
    new = pd.DataFrame(new_rows)
    if not new.empty:
        # Latest publication wins when several articles cover the same reference date.
        new = new.sort_values(
            ["published_at", "source_url"], na_position="first"
        ).drop_duplicates("period", keep="last")
        # An older duplicate must never replace a newer stored revision.
        if not old.empty:
            prior_by_date = old.set_index("period")

            def publication(value):
                return "" if pd.isna(value) else str(value)

            new = new[
                [
                    r["period"] not in prior_by_date.index
                    or publication(r.get("published_at"))
                    >= publication(prior_by_date.loc[r["period"]].get("published_at"))
                    for r in new.to_dict("records")
                ]
            ]
        merged, counts["inserted"], counts["updated"] = merge_revisions(
            old, new, ["period"]
        )
        counts["skipped"] += max(
            0, len(new_rows) - counts["inserted"] - counts["updated"]
        )
    else:
        merged = old
    if not merged.empty:
        merged = merged.sort_values("period")
        atomic_write_csv(merged, path)
        # Match the existing one-CSV-per-series convention, with explicit provenance.
        for product in ("gasoline", "diesel", "combined"):
            series = merged[
                [
                    "period",
                    f"{product}_inventory_tonnes",
                    "units",
                    "source",
                    "country",
                    "frequency",
                    "source_url",
                    "title",
                    "published_at",
                ]
            ].rename(columns={f"{product}_inventory_tonnes": "value"})
            series["series-description"] = (
                f"China {product.title() if product != 'combined' else 'Combined Gasoline + Diesel'} Commercial Inventory"
            )
            series["series"] = f"CHINA_{product.upper()}_COMMERCIAL_INVENTORY"
            if product != "combined":
                series["reported_wow_pct"] = merged[f"{product}_wow_pct"]
            else:
                series["formula"] = (
                    "gasoline_inventory_tonnes + diesel_inventory_tonnes (same observation date)"
                )
            atomic_write_csv(
                series, clean_dir / f"china_{product}_commercial_inventory_weekly.csv"
            )
        summary = snapshot(merged.to_dict("records"))
        summary["_data_sha256"] = data_digest(path)
        atomic_write_json(summary, clean_dir / "metrics.json")
    if archive_complete:
        state["archive_checked_at"] = now.isoformat()
    counts["failed"] = len(errors)
    # An old article that cannot be parsed is a permanent history gap: record it and
    # keep retrying, but do not fail every sync for it. Discovery/access failures and
    # failures inside the recent revision window still fail the run.
    historical = [
        message
        for period, message, restricted in article_failures
        if not restricted
        and not merged.empty
        and period != "unknown"
        and not recent_period(period, merged)
    ]
    fatal = [message for message in errors if message not in historical]
    counts["historical_failures"] = len(historical)
    status = "error" if fatal or merged.empty else "partial" if historical else "ok"
    if getattr(fetch, "last_upstream_success_at", None):
        state["last_upstream_success_at"] = fetch.last_upstream_success_at
    if status == "ok" and getattr(fetch, "upstream_fetches", None) == 0:
        status = "cached"
    state.update(
        parser_version=PARSER_VERSION if not fatal else state.get("parser_version"),
        articles=manifest,
        checked_at=utc_now(),
        archive_pages=list(visited),
        archive_exhausted=archive_complete
        if backfill
        else state.get("archive_exhausted", False),
        counts=counts,
        errors=errors,
        historical_failures=historical,
        status=status,
    )
    atomic_write_json(state, state_path)
    note = " | ".join(f"{k} {v}" for k, v in counts.items())
    print(f"\nMysteel China Products: {note}", flush=True)
    if not merged.empty:
        print(
            f"Coverage: {merged.period.min()} -> {merged.period.max()} ({len(merged)} weekly dates)",
            flush=True,
        )
    append_run_log(
        "Mysteel / Longzhong",
        "china_products_weekly",
        state["status"],
        before,
        len(merged),
        counts["inserted"],
        counts["updated"],
        note,
    )
    for error in errors:
        LOG.warning(error)
    if fatal or merged.empty:
        raise RuntimeError(
            f"Mysteel incomplete: {len(fatal)} failures; {len(merged)} stored dates. See state/mysteel_manifest.json"
        )
    if historical:
        print(
            f"Mysteel: {len(historical)} historical article(s) could not be parsed; recent data complete. See state/mysteel_manifest.json",
            flush=True,
        )
    return merged, counts


def recent_period(period, old):
    return (
        old.empty
        or period == "unknown"
        or period
        >= (pd.Timestamp(old.period.max()) - pd.Timedelta(days=70)).strftime("%Y-%m-%d")
    )
