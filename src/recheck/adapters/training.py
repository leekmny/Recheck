"""Versioned external trainer invocation and explicit checkpoint-to-provider binding."""

import hashlib
import re
import stat
import time
from pathlib import Path

from recheck.storage.codec import (
    atomic_output,
    canonical,
    digest,
    load_json,
    read_limited,
)
from recheck.storage.datasets import validate_training_manifest
from recheck.storage.store import forbid_credentials

from .errors import AdapterError
from .process import external_environment, run_process


def _identity(path):
    file = Path(path).resolve(strict=True)
    if not file.is_file():
        raise ValueError("일반 파일을 선택해 주세요.")
    with file.open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    return {"path": str(file), "size": file.stat().st_size, "sha256": checksum}


def _unchanged(record):
    try:
        actual = _identity(record["path"])
    except (OSError, ValueError, KeyError):
        raise AdapterError("ARTIFACT_CHANGED") from None
    if any(actual[k] != record.get(k) for k in actual):
        raise AdapterError("ARTIFACT_CHANGED")


def register_trainer(executable, version, script=None):
    if not isinstance(version, str) or not version.strip() or len(version) > 120:
        raise ValueError("trainer 버전을 입력해 주세요.")
    binary = _identity(executable)
    if Path(binary["path"]).suffix.lower() != ".exe":
        raise ValueError("trainer 또는 인터프리터 실행 파일(.exe)을 선택해 주세요.")
    registration = {"executable": binary, "version": version, "script": None}
    if script:
        registered = _identity(script)
        if Path(registered["path"]).suffix.lower() != ".py":
            raise ValueError("Python 스크립트(.py)를 선택해 주세요.")
        probe = run_process(
            [binary["path"], "-I", "-c", "import sys; print(sys.version_info.major)"],
            timeout=5,
            env=external_environment(),
        )
        if probe.returncode or probe.stdout.strip() != "3":
            raise AdapterError("INVALID_INTERPRETER")
        registration["script"] = registered
    return registration


def register_checkpoint(path, format="unknown"):
    file = _identity(path)
    declared = str(format or "unknown").lower()
    with open(file["path"], "rb") as stream:
        magic = stream.read(4)
    actual = "gguf" if magic == b"GGUF" else "unknown"
    return {
        **file,
        "format": declared,
        "detected_format": actual,
        "status": "BLOCKED",
        "reason": "PROVIDER_MAPPING_REQUIRED",
    }


def check_mapping(checkpoint, provider, timeout=10):
    """Match file content to the model weight blob reported by Ollama's Modelfile."""
    try:
        _unchanged(checkpoint)
        with Path(checkpoint["path"]).open("rb") as stream:
            if stream.read(4) != b"GGUF" or checkpoint["format"] not in {
                "unknown",
                "gguf",
            }:
                raise AdapterError("CONVERSION_OR_OTHER_PROVIDER_REQUIRED")
        deadline = time.monotonic() + timeout
        info = provider.check(timeout)
        if info.get("status") != "READY" or not info.get("digest"):
            raise AdapterError("MODEL_IDENTITY_UNKNOWN")
        shown = provider.show(max(0.001, deadline - time.monotonic()))
        lines = [
            line.strip().split(None, 1)
            for line in str(shown.get("modelfile", "")).splitlines()
        ]
        refs = [
            pair[1].strip('"')
            for pair in lines
            if len(pair) == 2 and pair[0].upper() == "FROM"
        ]
        if (
            not isinstance(shown.get("details"), dict)
            or shown["details"].get("format") != "gguf"
            or len(refs) != 1
            or not re.fullmatch(
                r"(?:.*[/\\])?sha256[-:]" + checkpoint["sha256"], refs[0]
            )
        ):
            raise AdapterError("CHECKPOINT_BINDING_UNVERIFIED")
        if (
            provider.check(max(0.001, deadline - time.monotonic())).get("digest")
            != info["digest"]
        ):
            raise AdapterError("MODEL_CHANGED")
        return {
            "status": "READY",
            "provider_model": info["model_id"],
            "provider_digest": info["digest"],
            "checkpoint_sha256": checkpoint["sha256"],
            "format": "gguf",
            "evidence": "ollama.show.FROM",
        }
    except AdapterError as error:
        return {"status": "BLOCKED", "reason": error.code}


def _work_file(directory, name):
    # Contract accepts flat filenames only. Junctions, symlinks, hardlinks and NTFS
    # streams must not let an untrusted response select some other user's file.
    if (
        not isinstance(name, str)
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", name)
        or name.endswith(".")
        or Path(name).is_reserved()
    ):
        raise AdapterError("INVALID_ARTIFACT")
    file = directory / name
    try:
        status = file.lstat()
        safe = (
            stat.S_ISREG(status.st_mode)
            and status.st_nlink == 1
            and not (
                getattr(status, "st_file_attributes", 0)
                & stat.FILE_ATTRIBUTE_REPARSE_POINT
            )
            and not directory.is_symlink()
            and not directory.is_junction()
            and file.resolve().parent == directory
        )
    except OSError:
        safe = False
    if not safe:
        raise AdapterError("INVALID_ARTIFACT")
    return file


class TrainingAdapter:
    def __init__(self, registration):
        self.registration = registration

    def run(
        self,
        training_manifest,
        base_model,
        config,
        seed,
        timeout,
        work_dir,
        cancelled=lambda: False,
        on_line=None,
    ):
        manifest = validate_training_manifest(training_manifest)
        if (
            not isinstance(base_model, str)
            or not base_model.strip()
            or not isinstance(config, dict)
        ):
            raise ValueError("기본 모델과 trainer 설정을 확인해 주세요.")
        forbid_credentials(config)
        if not any(row["split"] == "train" for row in manifest["tasks"]):
            raise ValueError("train 분할에 작업이 필요합니다.")
        deadline = time.monotonic() + timeout

        def check_budget():
            if cancelled():
                raise AdapterError("CANCELLED")
            left = deadline - time.monotonic()
            if left <= 0:
                raise AdapterError("TIMEOUT")
            return left

        check_budget()
        executable = self.registration["executable"]
        _unchanged(executable)
        argv = [executable["path"]]
        script = self.registration.get("script")
        if script:
            _unchanged(script)
            argv.append(script["path"])
        root = Path(work_dir).resolve()
        root.mkdir(parents=True, exist_ok=False)
        work = root / "work"
        work.mkdir()
        data = canonical(manifest)
        provenance = {
            "protocol_version": "1.0.0",
            "dataset_id": manifest["dataset_id"],
            "dataset_version": manifest["dataset_version"],
            "manifest_sha256": digest(data),
            "trainer": self.registration,
            "base_model": base_model,
            "config": config,
            "config_sha256": digest(canonical(config)),
            "seed": seed,
            "timeout_seconds": timeout,
        }
        body = {**provenance, "manifest_path": "training.json"}
        signature = digest(canonical(body))
        request = canonical({**body, "request_sha256": signature})
        for name, content in (("training.json", data), ("request.json", request)):
            for folder in (root, work):
                with atomic_output(folder / name) as stream:
                    stream.write(content)
        result = run_process(
            [*argv, "--request", "request.json", "--response", "result.json"],
            cwd=work,
            env=external_environment(),
            timeout=check_budget(),
            cancelled=cancelled,
            on_line=on_line,
        )
        if result.returncode != 0:
            raise AdapterError(
                "TRAINER_FAILED", f"TRAINER_FAILED ({result.returncode})"
            )
        response = load_json(read_limited(_work_file(work, "result.json"), 64 * 1024))
        if (
            not isinstance(response, dict)
            or set(response) != {"request_sha256", "checkpoint", "format"}
            or response["request_sha256"] != signature
            or not isinstance(response["format"], str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,39}", response["format"])
        ):
            raise AdapterError("INVALID_RESPONSE")
        checkpoint_source = _work_file(work, response["checkpoint"])
        if checkpoint_source.name.lower() in {
            "result.json",
            "training.json",
            "request.json",
        }:
            raise AdapterError("INVALID_ARTIFACT")
        target = root / "checkpoint"
        checksum = hashlib.sha256()
        with checkpoint_source.open("rb") as src, atomic_output(target) as dst:
            magic = src.read(4)
            if not magic:
                raise AdapterError("INVALID_ARTIFACT")
            src.seek(0)
            while chunk := src.read(1024 * 1024):
                check_budget()
                checksum.update(chunk)
                dst.write(chunk)
        checkpoint = {
            "path": str(target),
            "size": target.stat().st_size,
            "sha256": checksum.hexdigest(),
            "format": response["format"],
            "detected_format": "gguf" if magic == b"GGUF" else "unknown",
            "status": "BLOCKED",
            "reason": "PROVIDER_MAPPING_REQUIRED",
        }
        with atomic_output(root / "result.json") as stream:
            stream.write(canonical(response))
        return {
            "checkpoint": checkpoint,
            "provenance": provenance,
            "request_sha256": signature,
        }
