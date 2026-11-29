import hashlib
import sys
import threading
from pathlib import Path

import pytest

from recheck.adapters.errors import AdapterError
from recheck.adapters.training import (
    TrainingAdapter,
    check_mapping,
    register_checkpoint,
    register_trainer,
)

HARNESS = Path(__file__).parent / "fixtures" / "trainer_harness.py"


def manifest():
    return {
        "dataset_id": "synthetic",
        "dataset_version": "1",
        "protocol_version": "1.0.0",
        "split_policy": {"id": "manual", "version": "1"},
        "tasks": [
            {
                "task_id": "one",
                "description": "public example",
                "split": "train",
                "dsl_id": "demo",
                "dsl_version": "1",
                "constraints": {},
                "public_examples": [{"id": "a", "input": 1, "expected": 2}],
            }
        ],
    }


def test_training_artifact_and_cancel(tmp_path):
    registration = register_trainer(sys.executable, "harness1", HARNESS)
    trainer = TrainingAdapter(registration)
    logs = []
    result = trainer.run(
        manifest(),
        "base:1",
        {},
        18,
        10,
        tmp_path / "한글 경로",
        on_line=lambda name, line: logs.append(line),
    )
    cp = result["checkpoint"]
    assert "fixture training started" in logs
    assert cp["sha256"] == hashlib.sha256(b"SYNTHETIC CHECKPOINT\n").hexdigest()
    assert Path(cp["path"]).read_bytes() == b"SYNTHETIC CHECKPOINT\n"
    assert cp["status"] == "BLOCKED" and result["provenance"]["seed"] == 18
    stop = threading.Event()
    with pytest.raises(AdapterError, match="CANCELLED"):
        trainer.run(
            manifest(),
            "base:1",
            {"delay_seconds": 20},
            18,
            10,
            tmp_path / "cancel",
            on_line=lambda *args: stop.set(),
            cancelled=stop.is_set,
        )
    assert not (tmp_path / "cancel" / "checkpoint").exists()


def test_refuse_changed_trainer_and_evaluation(tmp_path):
    script = tmp_path / "copy.py"
    script.write_bytes(HARNESS.read_bytes())
    trainer = TrainingAdapter(register_trainer(sys.executable, "1", script))
    data = manifest()
    data["tasks"][0]["split"] = "evaluation"
    with pytest.raises(ValueError):
        trainer.run(data, "base", {}, None, 5, tmp_path / "bad_data")
    with pytest.raises(ValueError):
        trainer.run(
            manifest(),
            "base",
            {"remote": {"api_key": "synthetic-secret"}},
            None,
            5,
            tmp_path / "secret",
        )
    assert not (tmp_path / "secret").exists()
    script.write_text("raise RuntimeError('should never execute')")
    with pytest.raises(AdapterError, match="ARTIFACT_CHANGED"):
        trainer.run(manifest(), "base", {}, None, 5, tmp_path / "changed")


def test_escape_in_trainer_result(tmp_path):
    script = tmp_path / "escape.py"
    script.write_text(
        "import sys,json,pathlib\n"
        "job=json.loads(pathlib.Path(sys.argv[2]).read_text(encoding='utf8'))\n"
        "pathlib.Path(sys.argv[4]).write_text(json.dumps({'checkpoint':'../private',"
        "'format':'fixture','request_sha256':job['request_sha256']}))"
    )
    trainer = TrainingAdapter(register_trainer(sys.executable, "1", script))
    with pytest.raises(AdapterError, match="INVALID_ARTIFACT"):
        trainer.run(manifest(), "base", {}, None, 5, tmp_path / "escape")


def test_mapping_validates_local_bytes_and_provider_blob(tmp_path):
    path = tmp_path / "model.gguf"
    path.write_bytes(b"GGUF" + b"\x03\x00\x00\x00" + b"fixture bytes")
    checkpoint = register_checkpoint(path, "gguf")
    blob = checkpoint["sha256"]

    class Provider:
        def check(self, timeout):
            return {"status": "READY", "model_id": "demo", "digest": "e" * 64}

        def show(self, timeout):
            return {
                "details": {"format": "gguf"},
                "modelfile": "FROM /server/models/blobs/sha256-" + blob,
            }

    assert check_mapping(checkpoint, Provider())["status"] == "READY"
    blob = "f" * 64
    assert check_mapping(checkpoint, Provider())["status"] == "BLOCKED"
    path.write_bytes(b"changed")
    assert check_mapping(checkpoint, Provider())["reason"] == "ARTIFACT_CHANGED"
