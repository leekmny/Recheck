"""Explicitly unconfigured module entry point for module integrators (standard library only)."""

import argparse
import hashlib
import json
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--request", required=True, type=Path)
    parser.add_argument("--response", required=True, type=Path)
    args = parser.parse_args()
    data = args.request.read_bytes()
    req = json.loads(data)
    common = (
        "request_id",
        "candidate_id",
        "candidate_sha256",
        "run_id",
        "attempt_id",
        "adapter_id",
        "adapter_version",
        "adapter_sha256",
        "protocol",
        "protocol_version",
        "stage",
    )
    res = {k: req[k] for k in common}
    res.update(
        status="unsupported",
        request_sha256=hashlib.sha256(data).hexdigest(),
        artifacts=[],
        elapsed_ms=0,
    )
    if req["stage"] == "static":
        res.update(
            verdict="unsupported",
            diagnostics=[{"code": "NOT_CONFIGURED", "message": "정적 분석기 미설정"}],
        )
    else:
        res["results"] = []
    args.response.write_text(json.dumps(res), encoding="utf-8")


if __name__ == "__main__":
    main()
