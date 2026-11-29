"""Registered external module transport. Only explicitly selected executables are launched."""

from __future__ import annotations

import base64
import hashlib
import json
import platform
import stat
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from typing import Literal

from pydantic import Field

from recheck.adapters.errors import AdapterError
from recheck.adapters.process import external_environment, run_process
from recheck.contracts.protocol import (
    ID,
    ContractError,
    Wire,
    canonical,
    digest,
    unique_fields,
    validated_response,
)


class DSL(Wire):
    id: ID
    version: ID


class Capabilities(Wire):
    isolation: ID
    time_limit: bool
    memory_limit: bool


class Descriptor(Wire):
    kind: Literal["static", "dynamic"]
    adapter_id: ID
    adapter_version: ID
    protocol_version: Literal["1.0.0"]
    supported_os: list[ID] = Field(min_length=1)
    dsl: list[DSL] = Field(min_length=1)
    runtime: ID
    executable: str = Field(min_length=1)
    entrypoint: str | None = None
    resources: list[str] = Field(default_factory=list, max_length=128)
    capabilities: Capabilities


def file_digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def register_module(path: Path, kind: str) -> dict:
    path = Path(path).resolve(strict=True)
    with path.open("rb") as stream:
        data = stream.read(131073)
    if len(data) > 131072:
        raise ValueError("모듈 등록 파일이 너무 큽니다.")
    descriptor = Descriptor.model_validate(
        json.loads(data, object_pairs_hook=unique_fields)
    )
    if descriptor.kind != kind:
        raise ValueError("선택한 모듈의 담당 단계가 다릅니다.")
    config = descriptor.model_dump()
    files = {}
    for value in [descriptor.executable, descriptor.entrypoint, *descriptor.resources]:
        if value is not None and value not in files:
            target = (path.parent / value).resolve(strict=True)
            if not target.is_file():
                raise ValueError("실행 파일 또는 의존 파일을 찾을 수 없습니다.")
            files[value] = {"path": str(target), "sha256": file_digest(target)}
    return {"descriptor": config, "files": files}


def collect_file(root: Path, name: str, max_size: int) -> bytes:
    """After child-tree shutdown, accept ordinary single-link files in this job directory."""
    windows = PureWindowsPath(name)
    components = name.replace("\\", "/").split("/")
    if (
        windows.anchor
        or not components
        or any(
            p in ("", ".", "..")
            or ":" in p
            or p.endswith((".", " "))
            or PureWindowsPath(p).is_reserved()
            for p in components
        )
    ):
        raise ContractError("invalid artifact path")
    path = root
    for component in [None, *components]:
        if component is not None:
            path = path / component
        info = path.lstat()
        if (
            stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0)
            & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ContractError("linked artifacts are not allowed")
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > max_size:
        raise ContractError("invalid artifact type or size")
    with path.open("rb") as stream:
        data = stream.read(max_size + 1)
    if len(data) != info.st_size:
        raise ContractError("artifact length changed")
    return data


class ExternalModule:
    def __init__(self, registration):
        self.config = Descriptor.model_validate(registration["descriptor"])
        self.files = registration["files"]
        self.stage = self.config.kind

    def check(self, task):
        if platform.system() not in self.config.supported_os or not any(
            (d.id, d.version) == (task["dsl_id"], task["dsl_version"])
            for d in self.config.dsl
        ):
            raise AdapterError("UNSUPPORTED")
        if self.stage == "dynamic" and (
            not self.config.capabilities.time_limit
            or not self.config.capabilities.memory_limit
            or self.config.capabilities.isolation.lower() == "none"
        ):
            raise AdapterError(
                "UNSUPPORTED",
                "동적 모듈에 필요한 격리 및 시간·메모리 제한을 확인하세요.",
            )
        hashes = {}
        for index, key in enumerate(
            [self.config.executable, self.config.entrypoint, *self.config.resources]
        ):
            if key is None:
                continue
            file = self.files[key]
            try:
                actual = file_digest(file["path"])
            except OSError as error:
                raise AdapterError("ARTIFACT_CHANGED") from error
            if actual != file["sha256"]:
                raise AdapterError("ARTIFACT_CHANGED")
            hashes[str(index)] = actual
        return {
            "adapter_id": self.config.adapter_id,
            "adapter_version": self.config.adapter_version,
            "adapter_sha256": digest(canonical(hashes)),
        }

    def describe(self):
        return {
            **self.config.model_dump(exclude={"executable", "entrypoint", "resources"}),
            "artifact_hashes": [v["sha256"] for v in self.files.values()],
        }

    def invoke(self, request, *, timeout, cancelled, emit_artifact, on_log=None):
        identity = self.check(request["task"])
        if self.stage != request["stage"] or any(
            request[k] != v for k, v in identity.items()
        ):
            raise ContractError("module identity mismatch")
        with TemporaryDirectory(prefix="recheck-module-") as scratch:
            root = Path(scratch)
            (root / "request.json").write_bytes(canonical(request))
            argv = [self.files[self.config.executable]["path"]]
            if self.config.entrypoint:
                argv.append(self.files[self.config.entrypoint]["path"])
            argv.extend(
                [
                    "--request",
                    str(root / "request.json"),
                    "--response",
                    str(root / "response.json"),
                ]
            )
            proc = run_process(
                argv,
                cwd=root,
                timeout=timeout,
                cancelled=cancelled,
                env=external_environment(),
            )
            if on_log:
                for name, value in (("stdout", proc.stdout), ("stderr", proc.stderr)):
                    if value:
                        on_log({"stream": name, "line": value})
            if proc.returncode:
                raise AdapterError("MODULE_ERROR")
            try:
                data = collect_file(root, "response.json", 4 * 1024 * 1024)
                response = json.loads(
                    data.decode("utf-8"), object_pairs_hook=unique_fields
                )
                response = validated_response(request, response)
                total = 0
                artifacts = []
                paths = set()
                for artifact in response["artifacts"]:
                    name = artifact["path"]
                    canonical_name = PureWindowsPath(name)
                    total += artifact["size"]
                    if (
                        total > 8 * 1024 * 1024
                        or canonical_name in paths
                        or canonical_name
                        in (
                            PureWindowsPath("request.json"),
                            PureWindowsPath("response.json"),
                        )
                    ):
                        raise ContractError("invalid artifact collection")
                    paths.add(canonical_name)
                    data = collect_file(root, name, artifact["size"])
                    if (
                        len(data) != artifact["size"]
                        or digest(data) != artifact["sha256"]
                    ):
                        raise ContractError("artifact identity mismatch")
                    artifacts.append(
                        {
                            **artifact,
                            "attempt_id": request["attempt_id"],
                            "request_id": request["request_id"],
                            "name": f"{request['request_id']}/{canonical_name.as_posix()}",
                            "data_b64": base64.b64encode(data).decode("ascii"),
                        }
                    )
            except (ValueError, OSError, RecursionError) as error:
                raise ContractError("invalid module response or artifact") from error
            for artifact in artifacts:
                emit_artifact(artifact)
            return response
