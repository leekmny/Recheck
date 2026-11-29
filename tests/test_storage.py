import base64
import copy
import csv
import hashlib
import io
import json
import uuid
import zipfile
from pathlib import Path

import pytest

from recheck.storage import Store

DEMO = Path(__file__).resolve().parents[1] / "examples" / "demo.json"


def test_public_pass_needs_a_final_candidate(tmp_path):
    store = Store(tmp_path)
    run = store.create_run({"task_id": "example"}, {}, "fixture")
    store.start_run(run)
    with pytest.raises(ValueError):
        store.finish_run(run, {"run_status": "completed", "public_verdict": "PASS"})
    assert store.detail(run)["run_status"] == "running"


def write_json(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    return path


def test_atomic_import_cross_split_and_training_privacy(tmp_path):
    store = Store(tmp_path / "db")
    base = json.loads(DEMO.read_text(encoding="utf-8"))
    store.import_dataset(DEMO)
    store.import_dataset(DEMO)
    assert len(store.datasets()) == 1
    bad = copy.deepcopy(base)
    bad.update(dataset_id="other")
    row = bad["tasks"][0]
    row.update(task_id="renamed", split="evaluation")
    row["public_examples"][0]["id"] = "renamed-example"
    with pytest.raises(ValueError):
        store.import_dataset(write_json(tmp_path / "duplicate.json", bad))
    assert len(store.datasets()) == 1
    manifest = store.training_manifest("demo", "1")
    assert manifest["tasks"] and all(
        t["split"] in ("train", "dev") for t in manifest["tasks"]
    )
    assert "evaluation_set" not in manifest and "demo-task" not in json.dumps(manifest)
    bad["tasks"][0]["hidden_cases"] = ["sensitive"]
    with pytest.raises(ValueError):
        store.import_dataset(write_json(tmp_path / "hidden.json", bad))


def test_recovery_retains_partial_attempt_and_does_not_resume(tmp_path):
    store = Store(tmp_path)
    task = {"task_id": "t"}
    run = store.create_run(task, {}, "fixture")
    store.start_run(run)
    store.event(run, {"type": "progress", "stage": "static"})
    with pytest.raises(ValueError):
        store.create_run(task, {}, "fixture")
    again = Store(tmp_path)
    assert again.recover() == 1
    assert again.recover() == 0
    assert again.detail(run)["events"][0]["stage"] == "static"
    assert again.detail(run)["run_status"] == "interrupted"
    again.finish_run(run, {"run_status": "completed"})
    assert again.detail(run)["run_status"] == "interrupted"


def test_recovery_removes_only_owned_trainer_staging_files(tmp_path):
    store = Store(tmp_path)
    run = store.create_run({"task_id": "t"}, {}, "fixture", kind="training")
    store.start_run(run)
    directory = tmp_path / "training" / run
    work = directory / "work"
    work.mkdir(parents=True)
    staging = directory / ".recheck-a_123456.tmp"
    keep = [
        directory / "request.json",
        directory / "training.json",
        directory / "checkpoint.bin",
        work / ".recheck-a_123456.tmp",
        directory / ".recheck-operator-notes.tmp",
    ]
    for file in [staging, *keep]:
        file.write_bytes(b"test")
    assert store.recover() == 1
    assert not staging.exists()
    assert all(file.exists() for file in keep)


def complete(store, task):
    run = store.create_run(task, {"seed": 1}, "fixture")
    store.start_run(run)
    cid = str(uuid.uuid4())
    source = "SYNTHETIC RESULT\n"
    sha = hashlib.sha256(source.encode()).hexdigest()
    store.event(
        run,
        {
            "type": "candidate",
            "payload": {"candidate_id": cid, "candidate_sha256": sha, "source": source},
        },
    )
    store.event(run, {"type": "log", "payload": "DO_NOT_PUBLISH"})
    store.finish_run(
        run,
        {
            "run_status": "completed",
            "static_verdict": "VALID",
            "public_verdict": "PASS",
            "final_candidate_id": cid,
            "final_candidate_sha256": sha,
            "termination_reason": "PUBLIC_PASSED",
            "attempts": 1,
        },
    )
    return run


def test_context_bound_import_and_allowlist(tmp_path):
    store = Store(tmp_path / "db")
    store.import_dataset(DEMO)
    tasks = store.tasks("demo", "1")
    run1, run2 = (complete(store, t) for t in tasks[:2])
    req = store.export_handoff(run1, tmp_path / "a.zip")
    req2 = store.export_handoff(run2, tmp_path / "b.zip")
    with zipfile.ZipFile(tmp_path / "a.zip") as z:
        assert (
            hashlib.sha256(z.read("run-manifest.json")).hexdigest()
            == req["manifest_sha256"]
        )
        assert (
            hashlib.sha256(z.read("candidate.txt")).hexdigest()
            == req["candidate_sha256"]
        )
    aggregate = {**req, "evaluator_id": "team-test", "total": 3, "passed": 2}
    for change in (
        {"run_id": run2},
        {"request_id": req2["request_id"]},
        {"passed": 4},
        {"evaluation_version": "different"},
        {"details": ["hidden"]},
    ):
        with pytest.raises(ValueError):
            store.import_evaluation(
                write_json(tmp_path / "result.json", {**aggregate, **change})
            )
    store.import_evaluation(write_json(tmp_path / "result.json", aggregate))
    store.import_evaluation(tmp_path / "result.json")
    with pytest.raises(ValueError):
        store.import_evaluation(
            write_json(tmp_path / "result.json", {**aggregate, "passed": 1})
        )
    assert store.detail(run1)["independent_evaluation_status"] == "IMPORTED"
    assert store.detail(run2)["independent_evaluation_status"] == "REQUESTED"
    path = tmp_path / "report.json"
    store.export_summary(run1, path)
    report = json.loads(path.read_text(encoding="utf-8"))
    assert report["mode"] == "fixture" and report["evaluation_passed"] == 2
    assert "DO_NOT_PUBLISH" not in str(report) and "SYNTHETIC RESULT" not in str(report)
    assert str(tmp_path) not in str(report)
    store.export_summary(run1, tmp_path / "report.csv")
    assert (
        next(
            csv.DictReader(
                io.StringIO((tmp_path / "report.csv").read_text(encoding="utf-8-sig"))
            )
        )["run_id"]
        == run1
    )


def test_jsonl_reference_and_immutable_versions(tmp_path):
    store = Store(tmp_path / "db")
    metadata = json.loads(DEMO.read_text(encoding="utf-8"))
    rows = metadata.pop("tasks")
    rows[0]["public_examples"][0].update(input=None, expected=None)
    records = "\n".join(json.dumps(row) for row in rows)
    (tmp_path / "tasks.jsonl").write_text(records, encoding="utf-8")
    by_file = write_json(
        tmp_path / "manifest.json", metadata | {"tasks_file": "tasks.jsonl"}
    )
    first = store.import_dataset(by_file)
    second_file = tmp_path / "single.jsonl"
    second_file.write_text(json.dumps(metadata) + "\n" + records, encoding="utf-8")
    assert store.import_dataset(second_file) == first
    assert (
        store.training_manifest("demo", "1")["tasks"][0]["public_examples"][0][
            "expected"
        ]
        is None
    )
    rows[0]["source"] = "new-source"
    with pytest.raises(ValueError):
        store.import_dataset(
            write_json(tmp_path / "changed.json", metadata | {"tasks": rows})
        )
    with pytest.raises(ValueError):
        store.import_dataset(
            write_json(by_file, metadata | {"tasks_file": "../tasks.jsonl"})
        )


def test_artifact_registration_and_private_report(tmp_path):
    store = Store(tmp_path / "db")
    run = store.create_run({"task_id": "t"}, {}, "real")
    store.start_run(run)
    data = b"private-artifact"
    payload = {
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "name": "module/output.txt",
        "data_b64": base64.b64encode(data).decode(),
    }
    for mutation in (
        {"name": "../secret.txt"},
        {"name": "c:/users/x"},
        {"size": 0},
        {"sha256": "b" * 64},
    ):
        with pytest.raises(ValueError):
            store.event(run, {"type": "artifact", "payload": payload | mutation})
    store.event(run, {"type": "artifact", "payload": payload})
    store.finish_run(
        run,
        {
            "run_status": "error",
            "termination_reason": "C:/DO_NOT_PUBLISH",
            "extra_private_log": "DO_NOT_PUBLISH",
        },
    )
    detail = store.detail(run)
    assert (
        len(detail["events"]) == 1 and "data_b64" not in detail["events"][0]["payload"]
    )
    store.export_evidence(run, tmp_path / "evidence.zip")
    with zipfile.ZipFile(tmp_path / "evidence.zip") as z:
        inventory = json.loads(z.read("inventory.json"))
        for name, doc in inventory.items():
            assert hashlib.sha256(z.read(name)).hexdigest() == doc["sha256"]
        assert data in (z.read(name) for name in inventory)
    store.export_summary(run, tmp_path / "public.json")
    public = (tmp_path / "public.json").read_text(encoding="utf-8")
    assert "DO_NOT_PUBLISH" not in public and "private-artifact" not in public


def test_schema_documents_reflect_runtime_and_sample_result_valid():
    from recheck.storage import schema_files
    from recheck.storage.evaluation import Aggregate

    for name, schema in schema_files.documents():
        stored = Path(schema_files.__file__).parent / "schemas" / name
        assert json.loads(stored.read_text(encoding="utf-8")) == schema
    sample = DEMO.parents[1] / "evaluation" / "result.example.json"
    assert Aggregate.model_validate_json(sample.read_bytes()).passed == 3


@pytest.mark.parametrize(
    ("ending", "static_b", "public_b"),
    [
        ("recover", "VALID", "INDETERMINATE"),
        ("cancelled", "INVALID", "NOT_RUN"),
        ("error", "VALID", "FAIL"),
    ],
)
def test_unfinished_run_summary_uses_only_latest_committed_attempt(
    tmp_path, ending, static_b, public_b
):
    store = Store(tmp_path)
    run = store.create_run({"task_id": "t"}, {}, "fixture")
    store.start_run(run)

    def candidate(name):
        store.event(
            run,
            {
                "type": "candidate",
                "payload": {
                    "candidate_id": name,
                    "source": name,
                    "candidate_sha256": hashlib.sha256(name.encode()).hexdigest(),
                },
            },
        )

    def event(kind, stage, cid, **fields):
        store.event(
            run,
            {"type": kind, "stage": stage, "payload": {"candidate_id": cid, **fields}},
        )

    candidate("first")
    event("verdict", "review", "first", static_verdict="VALID", public_verdict="FAIL")
    candidate("latest")
    event("response", "static", "latest", status="ok", verdict=static_b.lower())
    if static_b == "VALID":
        event("request", "dynamic", "latest")
        # A kill after review but before final selection must not create a final candidate.
        event(
            "verdict",
            "review",
            "latest",
            static_verdict="VALID",
            public_verdict="PASS" if ending == "recover" else "FAIL",
        )
    if ending == "recover":
        assert store.recover() == 1
    else:
        store.finish_run(
            run,
            {
                "run_status": ending,
                "termination_reason": "TIMEOUT",
                "static_verdict": "NOT_RUN",
                "public_verdict": "NOT_RUN",
            },
        )
    result = store.detail(run)
    assert (result["attempts"], result["last_candidate_id"]) == (2, "latest")
    assert result["static_verdict"] == static_b and result["public_verdict"] == public_b
    assert (
        result["final_candidate_id"] is None
        and result["final_candidate_sha256"] is None
    )
    assert [
        e["payload"]["candidate_id"]
        for e in result["events"]
        if e["type"] == "candidate"
    ] == ["first", "latest"]
