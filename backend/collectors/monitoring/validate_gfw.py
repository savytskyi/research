from backend.collectors.monitoring.gfw import validate_committed, token_from_env
from backend.common.common import ROOT

if __name__ == "__main__":
    if not token_from_env(ROOT):
        print(
            "GFW validation SKIPPED: GFW_API_TOKEN absent; retained data was not refreshed."
        )
    else:
        manifest = validate_committed(ROOT)
        print("GFW PASS: validated generation; " + manifest["latency"])
