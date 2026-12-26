"""
Release-aware scheduler: syncs every source when its publisher releases new data and
retries with back-off while the release has not arrived. The web server leaves
the scheduler off by default. Set SR_SCHEDULER=1 in .env and restart the web server
to enable it, or run the scheduler separately. Run only one per data directory.

    python -m scripts.sync_scheduler              # run until stopped
    python -m scripts.sync_scheduler --once       # one tick (cron-friendly)
    python -m scripts.sync_scheduler --dry-run    # log what would run, run nothing

Sources and release rules: config/data_sources.json. See docs/data-sources.md.
Exit codes: 0 ok, 75 another scheduler is running.
"""

from backend.orchestration.scheduler import main


if __name__ == "__main__":
    raise SystemExit(main())
