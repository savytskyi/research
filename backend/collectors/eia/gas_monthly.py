"""Refresh U.S. natural gas monthly observations with the standard EIA collector."""

from ._sync import sync_eia
from backend.common.common import CONFIG, load_json
from backend.storage.system import append_run_log
from backend.common.redaction import redact_sensitive_text


def main():
    config = CONFIG / "eia_gas_monthly.json"
    failed = []
    for name in load_json(config):
        try:
            sync_eia(name, config_path=config)
        except Exception as error:
            message = redact_sensitive_text(error)
            failed.append(name)
            append_run_log("EIA", name, "error", note=message)
            print(f"Error syncing {name}: {message}")
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(main())
