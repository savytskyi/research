"""The smallest plugin service. The research module runs in QuantLab, not here."""

import json
import sys

for line in sys.stdin:
    message = json.loads(line)
    results = {
        "hello": {"apiVersion": 1},
        "health": {"healthy": True, "updates": {}},
        "request": {"status": 404, "data": None},
    }
    result = results.get(message["method"], {})
    print(json.dumps({"id": message["id"], "ok": True, "result": result}), flush=True)
