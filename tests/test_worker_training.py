"""Launch the same bounded supervisor and worker entrypoints as the desktop buttons."""

import json
import os
import sys
import threading
from pathlib import Path

import pytest

from recheck.adapters.modules import register_module
from recheck.adapters.training import register_checkpoint, register_trainer
from recheck.storage import Store
from recheck.worker import supervisor

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows onedir worker")


@pytest.fixture
def database(tmp_path, monkeypatch):
    # Optionally repeat these tests against an already built Windows worker.
    binary = os.environ.get("RECHECK_TEST_WORKER")
    if binary:
        assert Path(binary).is_absolute() and Path(binary).is_file()
        monkeypatch.setattr(supervisor, "worker_command", lambda: [binary])
    store = Store(tmp_path / "연구 결과")
    store.import_dataset(ROOT / "examples" / "demo.json")
    return store


@pytest.mark.parametrize("cancel", [False, True])
def test_user_started_training_and_cancel(database, cancel):
    store = database
    trainer = register_trainer(
        sys.executable, "fixture-1", ROOT / "tests" / "fixtures" / "trainer_harness.py"
    )
    task = {"task_id": "demo", "dataset_id": "demo", "dataset_version": "1"}
    run = store.create_run(
        task,
        {"timeout_seconds": 15},
        "fixture",
        kind="training",
        config={
            "trainer": trainer,
            "base_model": "fixture-base",
            "seed": 17,
            "training_config": {"delay_seconds": 10 if cancel else 0},
        },
    )
    stop = threading.Event()

    def progress(stage):
        if cancel and "fixture training started" in stage:
            stop.set()

    report = supervisor.supervise(store, store.root, run, 15, stop.is_set, progress)
    assert report["worker_ready"] and report["run_id"] == run
    info = store.detail(run)
    assert info["public_verdict"] == "NOT_RUN"
    messages = [e["payload"]["line"] for e in info["events"] if e["type"] == "log"]
    assert "fixture training started" in messages
    if cancel:
        assert info["run_status"] == "cancelled"
        assert "training" not in info["result"]
    else:
        assert (
            info["termination_reason"] == "TRAINING_COMPLETED"
            and info["run_status"] == "completed"
        )
        checkpoint = info["result"]["training"]["checkpoint"]
        assert checkpoint["status"] == "BLOCKED"
        assert Path(checkpoint["path"]).read_bytes() == b"SYNTHETIC CHECKPOINT\n"
    projection = json.loads(
        (store.root / "training" / run / "training.json").read_text(encoding="utf8")
    )
    assert {row["task_id"] for row in projection["tasks"]} == {"demo-train", "demo-dev"}


@pytest.mark.parametrize("change", ["checkpoint", "module"])
def test_worker_rejects_changed_registered_files_before_generation(
    database, tmp_path, change
):
    store = database
    task = next(t for t in store.tasks("demo", "1") if t["task_id"] == "demo-task")
    # No service is running on this address. Any generation attempt would produce
    # a different termination reason from the registered artifact mismatch.
    config = {
        "model": {"base_url": "http://127.0.0.1:1", "model_id": "fixture-test:v1"}
    }
    file = tmp_path / "helper.py"
    file.write_text("# synthetic")
    if change == "checkpoint":
        config["model"]["checkpoint"] = register_checkpoint(file)
    else:
        for kind in ("static", "dynamic"):
            path = tmp_path / f"{kind}.json"
            path.write_text(
                json.dumps(
                    {
                        "kind": kind,
                        "adapter_id": "test",
                        "adapter_version": "1",
                        "protocol_version": "1.0.0",
                        "supported_os": ["Windows"],
                        "dsl": [{"id": "fixture-only", "version": "1"}],
                        "runtime": "Python 3",
                        "executable": sys.executable,
                        "entrypoint": file.name,
                        "capabilities": {
                            "isolation": "none",
                            "time_limit": False,
                            "memory_limit": False,
                        },
                    }
                )
            )
            config[kind] = register_module(path, kind)
    file.write_text("# changed after registration")
    run = store.create_run(task, {}, "real", config=config)
    supervisor.supervise(store, store.root, run, 10, lambda: False, lambda stage: None)
    info = store.detail(run)
    assert info["run_status"] == "blocked"
    assert info["termination_reason"] == "ARTIFACT_CHANGED"
    assert not any(e["type"] == "generation_request" for e in info["events"])


def test_desktop_training_button_registers_completed_checkpoint(database):
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication, QPushButton

    from recheck.ui.window import MainWindow

    app = QApplication.instance() or QApplication([])
    trainer = register_trainer(
        sys.executable, "test", ROOT / "tests" / "fixtures" / "trainer_harness.py"
    )
    database.set_setting("trainer", trainer | {"synthetic": True})
    window = MainWindow(database, database.root)
    window.show()
    app.processEvents()
    window.models.base.setText("synthetic-base")
    window.models.seconds.setValue(12)
    loop = QEventLoop()
    window.job_done.connect(loop.quit)
    start = next(
        b
        for b in window.models.widget.findChildren(QPushButton)
        if b.text() == "학습 시작"
    )
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)
    try:
        timer.start(25000)
        start.click()
        loop.exec()
        assert timer.isActive(), "Desktop training did not finish"
        assert window.thread is None
        assert database.history()[0]["termination_reason"] == "TRAINING_COMPLETED"
        (checkpoint,) = database.get_setting("checkpoints", [])
        assert checkpoint["status"] == "BLOCKED"
        assert window.models.checkpoints.count() == 2
        assert "fixture training started" in window.activity.toPlainText()
    finally:
        timer.stop()
        window.close()
        app.processEvents()
