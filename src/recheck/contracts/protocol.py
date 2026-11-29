"""Versioned wire models. Serialise the validated request once, before invoking a module."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter

PROTOCOL = "recheck.pipeline"
VERSION = "1.0.0"
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
ID = Annotated[str, Field(min_length=1, max_length=192)]
Positive = Annotated[int, Field(gt=0)]
Milliseconds = Annotated[float, Field(ge=0, allow_inf_nan=False)]


def canonical(obj) -> bytes:
    return json.dumps(
        obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


class Wire(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, allow_inf_nan=False, hide_input_in_errors=True
    )


class Policy(Wire):
    max_candidates: Annotated[int, Field(ge=1, le=100)] = 4
    timeout_seconds: Annotated[float, Field(gt=0, le=86400)] = 60.0
    max_tokens: Annotated[int, Field(ge=1, le=1048576)] = 2048
    tokens_per_candidate: Annotated[int, Field(ge=1, le=65536)] = 512
    repeat_limit: Annotated[int, Field(ge=1, le=100)] = 2
    repeat_on: Literal["candidate_and_feedback", "candidate", "feedback"] = (
        "candidate_and_feedback"
    )
    seed: int | None = None
    temperature: Annotated[float, Field(ge=0, le=2)] = 0.0
    module_timeout_seconds: Annotated[float, Field(gt=0, le=86400)] = 15.0
    candidate_time_ms: Positive = 1000
    candidate_memory_mb: Positive = 128


class Example(Wire):
    id: ID
    input: JsonValue
    expected: JsonValue


class Task(Wire):
    task_id: ID
    dataset_id: ID
    dataset_version: ID
    manifest_sha256: Digest
    description: Annotated[str, Field(min_length=1)]
    dsl_id: ID
    dsl_version: ID
    constraints: dict[str, JsonValue]
    public_examples: list[Example]


class Link(Wire):
    protocol: Literal["recheck.pipeline"]
    protocol_version: Literal["1.0.0"]
    request_id: ID
    run_id: ID
    attempt_id: ID
    candidate_id: ID
    candidate_sha256: Digest
    adapter_id: ID
    adapter_version: ID
    adapter_sha256: Digest


class Evidence(Wire):
    request_id: ID
    candidate_sha256: Digest
    request_sha256: Digest
    response_sha256: Digest
    verdict: Literal["valid"]


class Input(Link):
    task: Task
    source: str
    policy: Policy


class StaticRequest(Input):
    stage: Literal["static"]


class DynamicRequest(Input):
    stage: Literal["dynamic"]
    static_evidence: Evidence


class Artifact(Wire):
    path: Annotated[str, Field(min_length=1, max_length=512)]
    size: Annotated[int, Field(ge=0, le=4 * 1024 * 1024)]
    sha256: Digest


class Output(Link):
    request_sha256: Digest
    artifacts: list[Artifact] = Field(default_factory=list, max_length=16)


class Diagnostic(Wire):
    code: ID
    message: Annotated[str, Field(min_length=1, max_length=2000)]
    line: Positive | None = None
    column: Positive | None = None


class StaticResponse(Output):
    stage: Literal["static"]
    status: Literal["ok", "unsupported", "error"]
    verdict: Literal["valid", "invalid", "unsupported", "unavailable"]
    diagnostics: list[Diagnostic] = Field(max_length=64)
    elapsed_ms: Milliseconds


class Comparison(Wire):
    id: ID
    status: Literal[
        "ok", "candidate_error", "time_limit", "memory_limit", "error", "unsupported"
    ]
    comparison: Literal["match", "mismatch", "unavailable"]
    actual: JsonValue
    elapsed_ms: Milliseconds
    memory_bytes: Annotated[int, Field(ge=0)] | None = None
    limit_reason: Literal["time", "memory"] | None = None


class DynamicResponse(Output):
    stage: Literal["dynamic"]
    status: Literal["ok", "unsupported", "error"]
    results: list[Comparison]
    elapsed_ms: Milliseconds


REQUEST = TypeAdapter(
    Annotated[StaticRequest | DynamicRequest, Field(discriminator="stage")]
)
RESPONSE = TypeAdapter(
    Annotated[StaticResponse | DynamicResponse, Field(discriminator="stage")]
)


class ContractError(ValueError):
    pass


def validated_request(data: dict) -> dict:
    request = REQUEST.validate_python(data).model_dump()
    if digest(request["source"].encode("utf-8")) != request["candidate_sha256"]:
        raise ContractError("source hash mismatch")
    if (
        request["stage"] == "dynamic"
        and request["static_evidence"]["candidate_sha256"]
        != request["candidate_sha256"]
    ):
        raise ContractError("static proof belongs to another candidate")
    return request


def linked_fields(request: dict) -> dict:
    return {
        **{key: request[key] for key in Link.model_fields},
        "stage": request["stage"],
        "request_sha256": digest(canonical(request)),
    }


def validated_response(request: dict, response: dict) -> dict:
    parsed = RESPONSE.validate_python(response).model_dump()
    if any(parsed[field] != value for field, value in linked_fields(request).items()):
        raise ContractError("response context differs from canonical request")
    if parsed["stage"] == "static":
        allowed = {
            "ok": {"valid", "invalid"},
            "unsupported": {"unsupported"},
            "error": {"unavailable"},
        }
        if parsed["verdict"] not in allowed[parsed["status"]]:
            raise ContractError("inconsistent static status and verdict")
    return parsed


def protocol_schemas() -> dict:
    from recheck.adapters.modules import Descriptor

    return {
        "module-request.json": REQUEST.json_schema(),
        "module-response.json": RESPONSE.json_schema(),
        "module-registration.json": Descriptor.model_json_schema(),
        "policy.json": Policy.model_json_schema(),
    }


def check_bundled_schemas(directory=None):
    folder = Path(directory) if directory else Path(__file__).with_name("schemas")
    try:
        for name, expected in protocol_schemas().items():
            if json.loads((folder / name).read_bytes()) != expected:
                raise ValueError(name)
    except (OSError, ValueError) as exc:
        raise RuntimeError(
            "계약 스키마가 없거나 현재 버전과 다릅니다. 배포 ZIP 전체를 다시 풀어 주세요."
        ) from exc
