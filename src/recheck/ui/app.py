import argparse
import json
import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import QLockFile, QSettings, QStandardPaths, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from recheck.resources import check_resources, resource_root
from recheck.storage import Store
from recheck.ui.window import MainWindow


def write_report(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf8")


def main():
    parser = argparse.ArgumentParser(prog="Recheck")
    parser.add_argument("--smoke", type=Path, metavar="RESULT.json")
    parser.add_argument("--workspace", type=Path)
    args = parser.parse_args()
    app = QApplication([sys.argv[0]])
    app.setOrganizationName("Recheck")
    app.setApplicationName("Recheck")
    temporary = (
        tempfile.TemporaryDirectory(prefix="Recheck 시연 ") if args.smoke else None
    )
    lock = None
    try:
        check_resources()
        if temporary:
            root = Path(temporary.name) / "합성 작업 공간"
        else:
            default = QStandardPaths.writableLocation(
                QStandardPaths.StandardLocation.AppLocalDataLocation
            )
            root = args.workspace or Path(QSettings().value("workspace") or default)
        root = root.resolve()
        root.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(root / "workspace.lock"))
        lock.setStaleLockTime(0)
        if not lock.tryLock(0):
            raise ValueError("이 작업 공간을 사용하는 Recheck가 이미 열려 있습니다.")
        store = Store(root)
        recovered = store.recover()
        window = MainWindow(store, root)
        if recovered:
            window.statusBar().showMessage(
                f"이전 작업 {recovered}건을 interrupted로 복구했습니다."
            )
        window.show()
        if args.smoke:

            def finished(payload):
                try:
                    if "error" in payload:
                        raise ValueError(payload["error"])
                    d = store.detail(payload["run_id"])
                    report = {
                        k: d[k]
                        for k in (
                            "mode",
                            "run_status",
                            "public_verdict",
                            "attempts",
                            "final_candidate_sha256",
                        )
                    }
                    report.update(
                        qt_platform=app.platformName(),
                        worker_ready=payload["worker_ready"],
                        pages=window.pages.count(),
                        frozen=bool(getattr(sys, "frozen", False)),
                    )
                    if not (
                        report["public_verdict"] == "PASS"
                        and report["attempts"] == 3
                        and report["worker_ready"]
                    ):
                        raise ValueError(str(report))
                    window.navigation.setCurrentRow(4)
                    window.show_history()
                    if not window.run_summary.toPlainText().count("후보"):
                        raise ValueError("후보 이력 누락")
                    write_report(args.smoke, report)
                    app.exit(0)
                except Exception as exc:
                    write_report(args.smoke, {"error": str(exc)})
                    app.exit(1)

            store.import_dataset(resource_root() / "examples" / "demo.json")
            window.refresh()
            window.job_done.connect(finished)
            QTimer.singleShot(100, window.demo)

            def timeout():
                write_report(args.smoke, {"error": "SMOKE_TIMEOUT"})
                window.closing = True
                window.stop()
                if not window.thread:
                    app.exit(2)

            QTimer.singleShot(80000, timeout)
        return app.exec()
    except Exception as exc:
        if args.smoke:
            write_report(args.smoke, {"error": str(exc)})
        else:
            QMessageBox.critical(None, "Recheck", str(exc))
        return 1
    finally:
        if lock and lock.isLocked():
            lock.unlock()
        if temporary:
            temporary.cleanup()
