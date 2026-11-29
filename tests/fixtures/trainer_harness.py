"""Synthetic trainer fixture. Writes a marker file, performs no machine learning."""

import argparse
import json
import time
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--request", type=Path, required=True)
parser.add_argument("--response", type=Path, required=True)
args = parser.parse_args()
job = json.loads(args.request.read_text(encoding="utf-8"))
manifest = json.loads(Path(job["manifest_path"]).read_text(encoding="utf-8"))
assert all(row["split"] in {"train", "dev"} for row in manifest["tasks"])
print("fixture training started", flush=True)
time.sleep(float(job["config"].get("delay_seconds", 0)))
checkpoint = Path("fixture.checkpoint")
checkpoint.write_bytes(b"SYNTHETIC CHECKPOINT\n")
args.response.write_text(
    json.dumps(
        {
            "checkpoint": checkpoint.name,
            "format": "fixture",
            "request_sha256": job["request_sha256"],
        }
    ),
    encoding="utf-8",
)
