import argparse
import sys
from backend.collectors.monitoring.portwatch_global import (
    incomplete_collection,
    load_config,
    sync,
)
from backend.common.common import ROOT
from backend.storage.system import append_run_log
from backend.common.redaction import redact_sensitive_text
from backend.collectors.monitoring.provider_state import (
    ProviderResult,
    portwatch_access,
    report_noncollection,
)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Incremental IMF PortWatch ports, chokepoints and disruptions"
    )
    parser.add_argument(
        "--full-backfill",
        action="store_true",
        help="Explicitly reconcile all available history",
    )
    args = parser.parse_args(argv)
    try:
        access = portwatch_access(ROOT, "portwatch_global")
        if access is not None:
            print(f"{access.state}: {access.reason}")
            return access.exit_code
        manifest = sync(ROOT, load_config(ROOT), full=args.full_backfill)
        if isinstance(manifest, ProviderResult):
            print(f"{manifest.state}: {manifest.reason}")
            return manifest.exit_code
        summary = {d: s.get("status") for d, s in manifest["datasets"].items()}
        collection_failed = incomplete_collection(manifest["datasets"])
        try:
            append_run_log(
                "portwatch_global",
                "ports+chokepoints+disruptions",
                "failed" if collection_failed else "ok",
                note=str(summary),
            )
        except Exception as log_error:
            print(
                "PortWatch global committed; run log unavailable: "
                + redact_sensitive_text(log_error),
                file=sys.stderr,
            )
        print("PortWatch global committed: " + str(summary))
        return 1 if collection_failed else 0
    except Exception as exc:
        detail = redact_sensitive_text(exc)
        report_noncollection(ROOT, "portwatch_global", ProviderResult("failed", detail))
        try:
            append_run_log(
                "portwatch_global",
                "ports+chokepoints+disruptions",
                "failed",
                note=detail,
            )
        except Exception:
            pass  # Report the collection error even when logging is unavailable.
        print(detail, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
