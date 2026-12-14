"""Mock `codex app-server` do testów kolektora: JSON-RPC na stdio, jak oficjalny Codex.

FAKE_CODEX_MODE: ok (domyślnie) | logged_out | silent (nie odpowiada na limity)."""
import json
import os
import sys

MODE = os.environ.get("FAKE_CODEX_MODE", "ok")
RESULT = {
    "ordinaryUsageAllowed": True,
    "rateLimits": None,
    "rateLimitsByLimitId": {
        "codex": {
            "limitId": "codex", "limitName": None, "planType": "business", "rateLimitReachedType": None,
            "primary": {"usedPercent": 42, "windowDurationMins": 300, "resetsAt": 1800003600},
            "secondary": {"usedPercent": 7, "windowDurationMins": 10080, "resetsAt": 1800300000},
            "credits": {"hasCredits": True, "unlimited": False, "balance": "12.5"},
        },
        "gpt-5-codex-mini": {
            "limitId": "gpt-5-codex-mini", "limitName": "Codex Mini", "planType": "business",
            "primary": {"usedPercent": 3, "windowDurationMins": 300, "resetsAt": 1800003600},
        },
    },
    "rateLimitResetCredits": {"availableCount": 1, "credits": []},
}

for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    method, reply = msg.get("method"), {"id": msg["id"]}
    if method == "initialize":
        reply["result"] = {"codexHome": os.environ.get("CODEX_HOME")}
    elif method == "account/read":
        reply["result"] = {"account": None if MODE == "logged_out" else {"type": "chatgpt", "planType": "business"}}
    elif method == "account/rateLimits/read":
        if MODE == "silent":
            continue
        reply["result"] = RESULT
    else:
        reply["error"] = {"code": -32601, "message": "unknown method"}
    print(json.dumps(reply), flush=True)
