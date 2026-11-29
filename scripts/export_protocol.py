"""Regenerate checked-in JSON Schemas and small, matched synthetic wire examples."""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from recheck.contracts.protocol import (  # noqa: E402 -- run from a source checkout
    PROTOCOL,
    REQUEST,
    VERSION,
    Policy,
    Task,
    canonical,
    digest,
    linked_fields,
    protocol_schemas,
    validated_response,
)
from recheck.core.fixtures import fixture_task  # noqa: E402


def examples():
    task = fixture_task()
    source = "fixture:identity"
    request = REQUEST.validate_python(
        {
            "protocol": PROTOCOL,
            "protocol_version": VERSION,
            "stage": "static",
            "run_id": "example-run",
            "attempt_id": "attempt-1",
            "candidate_id": "candidate-1",
            "candidate_sha256": digest(source.encode()),
            "request_id": "static-1",
            "adapter_id": "example-static",
            "adapter_version": "1",
            "adapter_sha256": digest(b"synthetic example only"),
            "task": {key: task[key] for key in Task.model_fields},
            "source": source,
            "policy": Policy().model_dump(),
        }
    ).model_dump()
    response = validated_response(
        request,
        {
            **linked_fields(request),
            "status": "ok",
            "verdict": "valid",
            "diagnostics": [],
            "elapsed_ms": 1.0,
        },
    )
    dynamic = REQUEST.validate_python(
        {
            **request,
            "stage": "dynamic",
            "request_id": "dynamic-1",
            "adapter_id": "example-dynamic",
            "static_evidence": {
                "verdict": "valid",
                "candidate_sha256": request["candidate_sha256"],
                "request_id": request["request_id"],
                "request_sha256": response["request_sha256"],
                "response_sha256": digest(canonical(response)),
            },
        }
    ).model_dump()
    failed = validated_response(
        dynamic,
        {
            **linked_fields(dynamic),
            "status": "ok",
            "elapsed_ms": 1.0,
            "results": [
                {
                    "id": ex["id"],
                    "status": "ok",
                    "actual": 0,
                    "comparison": "mismatch",
                    "elapsed_ms": 1.0,
                }
                for ex in task["public_examples"]
            ],
        },
    )
    return {
        "static-request.json": request,
        "static-valid.json": response,
        "dynamic-request.json": dynamic,
        "dynamic-mismatch.json": failed,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    for folder, entries in [
        (ROOT / "src/recheck/contracts/schemas", protocol_schemas()),
        (ROOT / "examples/protocol", examples()),
    ]:
        if not args.check:
            folder.mkdir(parents=True, exist_ok=True)
        for name, value in entries.items():
            # Requests are written as exact wire bytes, without trailing LF or BOM.
            data = (
                canonical(value)
                if folder.name == "protocol"
                else (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()
            )
            path = folder / name
            if args.check:
                if (
                    not path.is_file()
                    or path.read_bytes().replace(b"\r\n", b"\n") != data
                ):
                    raise SystemExit(
                        f"Regenerate {name} with scripts/export_protocol.py"
                    )
            else:
                path.write_bytes(data)


if __name__ == "__main__":
    main()
