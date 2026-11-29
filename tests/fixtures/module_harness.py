"""Synthetic external static adapter for transport and evidence tests only."""

import argparse
import json
from hashlib import sha256
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--request", required=True, type=Path)
    parser.add_argument("--response", required=True, type=Path)
    args = parser.parse_args()
    wire = args.request.read_bytes()
    req = json.loads(wire)
    args.request.unlink()
    fields = (
        "protocol",
        "protocol_version",
        "request_id",
        "run_id",
        "attempt_id",
        "candidate_id",
        "candidate_sha256",
        "adapter_id",
        "adapter_version",
        "adapter_sha256",
        "stage",
    )
    data = b"fixture evidence"
    Path("evidence.txt").write_bytes(data)
    response = {
        **{key: req[key] for key in fields},
        "request_sha256": sha256(wire).hexdigest(),
        "status": "ok",
        "verdict": "valid",
        "diagnostics": [],
        "elapsed_ms": 0,
        "artifacts": [
            {
                "path": "evidence.txt",
                "size": len(data),
                "sha256": sha256(data).hexdigest(),
            }
        ],
    }
    args.response.write_text(json.dumps(response), encoding="utf-8")


if __name__ == "__main__":
    main()
