"""Validate and publish manually supplied OPEC reports through Data Recovery."""

from datetime import date
import calendar
import fcntl
from io import BytesIO
import json
from pathlib import Path
import re
import time

from backend.recovery import RecoveryError
from backend.recovery.publish import FileTransaction

SOURCE, REPORT = "opec", "momr"
LOCK_WAIT_SECONDS = 1800


def month_name(vintage):
    year, month = map(int, vintage.split("-"))
    return f"{calendar.month_name[month]} {year}"


def consistency_warnings(previous, release):
    """Non-blocking anomaly notes against the previous stored report (shown and audited with the upload)."""
    if not previous:
        return ["No earlier report is stored; nothing to compare against."]
    warnings = []
    old = {
        (r["basis"], r["country"], r["period"]): r["value"]
        for r in previous["production"]
        if r["value"] is not None
    }
    for row in release["production"]:
        before = old.get((row["basis"], row["country"], row["period"]))
        if before is None or row["value"] is None:
            continue
        change = row["value"] - before
        if abs(change) >= max(150, 0.15 * abs(before)):
            warnings.append(
                f"{row['country']} {row['period']} ({row['basis']}): revised {before:g} → {row['value']:g} tb/d versus the {previous['vintage']} report"
            )
    old_forecasts = {
        (r["definition"], r["region"], r["period"]): r["value"]
        for r in previous["forecasts"]
    }
    for row in release["forecasts"]:
        before = old_forecasts.get((row["definition"], row["region"], row["period"]))
        if (
            before is not None
            and row["region"].lower().startswith("total world")
            and abs(row["value"] - before) >= 1.0
        ):
            warnings.append(
                f"{row['definition']} {row['region']} {row['period']}: {before:g} → {row['value']:g} mb/d versus the {previous['vintage']} report"
            )
    return warnings[:20]


class MomrAdapter:
    """OPEC MOMR PDFs: validate identity, then publish through opec.sync.sync(local_reports=...)."""

    def __init__(self, spec):
        self.spec = spec
        self.file_types = tuple(spec["file_types"])

    def validate_period(self, period, today=None):
        if not re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", period or ""):
            raise RecoveryError(
                "validation",
                "wrong_period",
                "The reporting period must be a month (YYYY-MM).",
            )
        if period > (today or date.today()).isoformat()[:7]:
            raise RecoveryError(
                "validation",
                "wrong_period",
                f"{month_name(period)} has not been published yet.",
            )
        return period

    def report_name(self, period):
        return f"OPEC Monthly Oil Market Report — {month_name(period)}"

    def stored(self, root, period):
        manifest = Path(root) / "data/clean/opec/manifest.json"
        rows = (
            json.loads(manifest.read_text()).get("releases", [])
            if manifest.exists()
            else []
        )
        return [r for r in rows if r["vintage"] == period]

    @staticmethod
    def identity(content, period=None):
        """(publication date, period) from the cover; RecoveryError if this is not an MOMR."""
        from pypdf import PdfReader
        from backend.collectors.opec.collector import cover_dates

        reader = PdfReader(BytesIO(content))
        pages = [
            reader.pages[i].extract_text(extraction_mode="layout")
            if "/Contents" in reader.pages[i]
            else ""
            for i in range(min(4, len(reader.pages)))
        ]
        text = "\n".join(pages)
        if (
            not re.search(r"monthly\s+oil\s+market\s+report", text, re.I)
            or "OPEC" not in text.upper()
        ):
            raise RecoveryError(
                "validation",
                "wrong_report",
                "This PDF is not an OPEC Monthly Oil Market Report (title not found on the first pages).",
            )
        dates = cover_dates(pages[0])
        if not dates:
            raise RecoveryError(
                "validation",
                "wrong_report",
                "The cover has no readable publication date. Upload the complete official PDF.",
            )
        months = {day[:7] for day in dates}
        if len(months) > 1 and period is None:
            raise RecoveryError(
                "validation",
                "ambiguous_period",
                "The cover contains several possible publication months. Select the report month shown on the cover.",
            )
        matching = (
            [day for day in dates if day[:7] == period] if len(months) > 1 else dates
        )
        if not matching:
            raise RecoveryError(
                "validation",
                "wrong_period",
                f"The selected month {period} does not match the report cover.",
            )
        if len(matching) > 1:
            raise RecoveryError(
                "validation",
                "wrong_report",
                "The cover contains more than one publication date for this month.",
            )
        released = matching[0]
        return released, released[:7]

    def ingest(self, root, task, upload, content, progress):
        from backend.collectors.opec import sync as opec_sync
        from backend.collectors.opec.collector import official, parse_pdf

        root = Path(root)
        requested = task["period"]
        progress("validation", "Identifying the OPEC publication month")
        try:
            released, period = self.identity(
                content, None if requested == "auto" else requested
            )
        except (ValueError, TypeError) as error:
            raise RecoveryError("validation", "wrong_report", str(error)) from error
        if requested != "auto" and period != requested:
            raise RecoveryError(
                "validation",
                "wrong_period",
                f"This is the {month_name(period)} report (published {released}). Select {month_name(period)}.",
            )
        cutoff = date.fromisoformat(upload["uploaded_at"][:10])
        self.validate_period(period, cutoff)
        if released > cutoff.isoformat():
            raise RecoveryError(
                "validation",
                "wrong_period",
                "The report has a future publication date.",
            )
        with self._lock(root, progress):
            manifest_path = root / "data/clean/opec/manifest.json"
            manifest = opec_sync.read(
                manifest_path, {"releases": [], "appendices": [], "targets": []}
            )
            progress("validation", "Verifying the stored OPEC archive")
            releases = opec_sync.load_releases(root, manifest)
            sha = upload["sha256"]
            existing = [r for r in releases if r["vintage"] == period]
            current, _ = opec_sync.current_reports(existing)
            repeated = any(r["sha256"] == sha for r in existing)
            if repeated and (
                current.get(period, {}).get("sha256") == sha
                or not upload["allow_revision"]
            ):
                return {
                    "outcome": "already_stored",
                    "vintage": period,
                    "message": f"This exact file is already stored for {month_name(period)}; nothing to publish.",
                }
            if existing and not upload["allow_revision"]:
                raise RecoveryError(
                    "validation",
                    "revision_conflict",
                    f"{month_name(period)} is already stored ({len(existing)} version(s), last from {existing[-1].get('url')}). "
                    'This file differs. Upload it again with "Replace as a newer revision" only if it is a corrected official revision.',
                )
            progress("parsing", "Extracting tables with the OPEC collector parser")
            try:
                release = parse_pdf(content, period)
            except ValueError as error:
                raise RecoveryError(
                    "parsing",
                    "parse_failure",
                    f"The OPEC parser rejected the file: {error}",
                ) from error
            previous = max(
                (r for r in releases if r["vintage"] < period),
                key=lambda r: r["vintage"],
                default=None,
            )
            warnings = consistency_warnings(previous, release)
            url = (
                task["download_url"]
                if (task.get("download_url") or "")
                .lower()
                .split("?")[0]
                .endswith(".pdf")
                else task["official_url"]
            )
            url = official(url or opec_sync.INDEX)
            index_path = root / "data/derived/opec/index.json"
            before = opec_sync.read(index_path, {})
            progress(
                "publication",
                "Publishing through the OPEC preparation (atomic, with rollback)",
            )
            with FileTransaction(
                [manifest_path, index_path, root / "state/opec_health.json"]
            ):
                opec_sync.sync(
                    root,
                    local_reports=[
                        {
                            "vintage": period,
                            "content": content,
                            "url": url,
                            "extra": {
                                "acquisition": "manual_upload",
                                "reinstated": repeated,
                                "recovery_upload_id": upload["id"],
                                "uploaded_filename": Path(upload["filename"]).name,
                            },
                        }
                    ],
                )
                page = self._verify(root, period, sha)
            # The upload does not pass through a scheduler run, so it requests the assessment itself (OPEC is a
            # priority source: the assessment lane starts it within one scheduler tick; docs/collectors.md).
            try:
                from backend.analytics.assessment import work_queue as assessment_queue

                assessment_queue.request(root, sources=["opec"], run="recovery_upload")
            except Exception as error:  # the report has already been published
                progress(
                    "publication",
                    f"Assessment refresh not queued: {type(error).__name__}: {error}",
                )
            return {
                "outcome": "published",
                "vintage": period,
                "released": release["released"],
                "revision": bool(existing),
                "source_url": url,
                "raw_file": upload.get("stored_path"),
                "warnings": warnings,
                "changes": self._changes(before, opec_sync.read(index_path, {}), page),
            }

    @staticmethod
    def _verify(root, period, sha):
        """The published index must now select this exact file for the period, with an intact page."""
        import hashlib

        index = json.loads((root / "data/derived/opec/index.json").read_text())
        item = next((v for v in index["vintages"] if v["vintage"] == period), None)
        if item is None:
            raise RecoveryError(
                "publication",
                "publication_failure",
                f"{period} is missing from the published OPEC index.",
            )
        content = (root / "data/derived/opec" / item["file"]).read_bytes()
        page = json.loads(content)
        if (
            hashlib.sha256(content).hexdigest() != item["sha256"]
            or page.get("sha256") != sha
        ):
            raise RecoveryError(
                "publication",
                "publication_failure",
                "The published OPEC page does not match the uploaded file.",
            )
        return page

    @staticmethod
    def _changes(before, after, page):
        revisions = sorted(
            (r for r in page["forecasts"] if r.get("revision")),
            key=lambda r: -abs(r["revision"]),
        )
        return {
            "latest_before": before.get("latest"),
            "latest_after": after.get("latest"),
            "stored_vintages_before": len(before.get("vintages", [])),
            "stored_vintages_after": len(after.get("vintages", [])),
            "production_cells": len(page["production"]),
            "production_months": sorted({r["period"] for r in page["production"]}),
            "forecast_cells": len(page["forecasts"]),
            "forecast_revisions": len(revisions),
            "largest_revisions": [
                {
                    k: r[k]
                    for k in (
                        "definition",
                        "region",
                        "period",
                        "previous",
                        "value",
                        "revision",
                    )
                }
                for r in revisions[:5]
            ],
            "basket": page.get("basket", []),
        }

    @staticmethod
    def _lock(root, progress):
        class Lock:
            def __enter__(self_inner):
                path = root / "state/opec.lock"
                path.parent.mkdir(parents=True, exist_ok=True)
                self_inner.handle = path.open("a")
                waited = 0
                while True:
                    try:
                        fcntl.flock(self_inner.handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        return self_inner
                    except BlockingIOError:
                        if waited == 0:
                            progress(
                                "validation",
                                "Waiting for the running OPEC sync to finish",
                            )
                        if waited >= LOCK_WAIT_SECONDS:
                            self_inner.handle.close()
                            raise RecoveryError(
                                "publication",
                                "error",
                                "The OPEC sync held its lock for 30 minutes; try again later.",
                            )
                        time.sleep(5)
                        waited += 5

            def __exit__(self_inner, *exc):
                self_inner.handle.close()

        return Lock()
