from backend.collectors.monitoring.notices import run

if __name__ == "__main__":
    results = run()
    statuses = {result["status"] for result in results}
    failed = "failed" in statuses
    blocked = "permission_required" in statuses and not statuses & {"ok", "partial"}
    raise SystemExit(int(failed or blocked))
