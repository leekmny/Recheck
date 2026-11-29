import json
import os
import subprocess
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from recheck.storage import Store
from recheck.ui.window import MainWindow
from recheck.worker.supervisor import worker_command

ROOT = Path(__file__).resolve().parents[1]


def test_first_launch_can_open_every_page(tmp_path):
    app = QApplication.instance() or QApplication([])
    window = MainWindow(Store(tmp_path), tmp_path)
    window.show()
    for index in range(window.navigation.count()):
        window.navigation.setCurrentRow(index)
        app.processEvents()
        assert window.pages.currentIndex() == index
    assert window.windowTitle() == "Recheck"
    assert window.navigation.count() == 6
    window.close()


def test_source_gui_and_worker_from_another_directory(tmp_path):
    result = tmp_path / "결과 smoke.json"
    env = os.environ | {"PYTHONPATH": str(ROOT / "src"), "PYTHONUTF8": "1"}
    child = subprocess.run(
        [sys.executable, "-m", "recheck", "--smoke", str(result)],
        cwd=tmp_path,
        env=env,
        timeout=90,
        capture_output=True,
    )
    assert child.returncode == 0, child.stderr.decode("utf8", "replace")
    report = json.loads(result.read_text("utf8"))
    assert report["public_verdict"] == "PASS"
    assert report["mode"] == "fixture"
    assert report["attempts"] == 3
    assert report["worker_ready"] is True
    assert report["pages"] == 6
    assert Path(worker_command()[0]).is_absolute()
