"""Subprocess contract with a deliberately tiny external synthetic module."""

import base64
import json
import os
import platform
import sys
from pathlib import Path

import pytest

from recheck.adapters.modules import ExternalModule, collect_file, register_module
from recheck.core.fixtures import fixture_adapters, fixture_task
from recheck.core.pipeline import execute


def descriptor(tmp_path):
    helper = Path(__file__).parent / "fixtures" / "module_harness.py"
    document = {
        "kind": "static",
        "adapter_id": "synthetic-harness",
        "adapter_version": "1",
        "protocol_version": "1.0.0",
        "supported_os": [platform.system()],
        "dsl": [{"id": "fixture-only", "version": "1"}],
        "executable": sys.executable,
        "entrypoint": str(helper),
        "runtime": "Python 3.12",
        "resources": [],
        "capabilities": {
            "isolation": "none",
            "time_limit": False,
            "memory_limit": False,
        },
    }
    descriptor_path = tmp_path / "module.json"
    descriptor_path.write_text(json.dumps(document), encoding="utf-8")
    return descriptor_path


def test_external_cannot_mutate_canonical_request_and_artifacts_are_verified(tmp_path):
    registration = register_module(descriptor(tmp_path), "static")
    model, _, dynamic = fixture_adapters("pass")
    events = []
    outcome = execute(
        "external-test",
        fixture_task(),
        {},
        model,
        ExternalModule(registration),
        dynamic,
        events.append,
        lambda: False,
    )
    assert outcome["public_verdict"] == "PASS"
    requests = [e["payload"] for e in events if e["type"] == "request"]
    assert requests[0]["source"] == "fixture:identity"
    (artifact,) = [e["payload"] for e in events if e["type"] == "artifact"]
    assert base64.b64decode(artifact["data_b64"]) == b"fixture evidence"


def test_changed_entrypoint_is_blocked(tmp_path):
    path = descriptor(tmp_path)
    doc = json.loads(path.read_text())
    entry = tmp_path / "runner.py"
    entry.write_bytes(b"# first")
    doc["entrypoint"] = entry.name
    path.write_text(json.dumps(doc), encoding="utf-8")
    module = ExternalModule(register_module(path, "static"))
    entry.write_bytes(b"# changed")
    model, _, dynamic = fixture_adapters("pass")
    result = execute(
        "blocked",
        fixture_task(),
        {},
        model,
        module,
        dynamic,
        lambda _: None,
        lambda: False,
    )
    assert result["termination_reason"] == "ARTIFACT_CHANGED"
    assert result["attempts"] == 0


@pytest.mark.parametrize(
    "name",
    [
        "..\\outside",
        "../outside",
        "C:/outside",
        "\\\\server\\share",
        "file:stream",
        "aux.txt",
        "nested/../outside",
    ],
)
def test_reject_outside_and_ambiguous_artifact_names(tmp_path, name):
    with pytest.raises(ValueError):
        collect_file(tmp_path, name, 512)


def test_reject_hard_link(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    outside = tmp_path / "outside"
    outside.write_text("private")
    os.link(outside, work / "claimed.txt")
    with pytest.raises(ValueError):
        collect_file(work, "claimed.txt", 512)
