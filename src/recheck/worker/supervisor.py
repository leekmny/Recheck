import json
import os
import sys
from pathlib import Path

from recheck.adapters.process import run_process
from recheck.resources import check_resources
from recheck.worker.jobs import READY, terminal


def worker_command():
    if getattr(sys, "frozen", False):
        return [str(Path(sys.executable).with_name("RecheckWorker.exe"))]
    return [sys.executable, "-m", "recheck.worker.jobs"]


def supervise(store, root, run_id, seconds, cancelled, progress):
    ready = False

    def on_line(stream, line):
        nonlocal ready
        if stream == "stdout" and line == READY:
            ready = True
            progress("Worker 연결")
        elif stream == "stdout":
            try:
                event = json.loads(line)
                stages = {
                    "preflight": "준비 검사",
                    "generate": "후보 생성",
                    "static": "정적 검사",
                    "dynamic": "공개 실행",
                    "review": "후보 판정",
                    "training": "학습",
                    "error": "오류",
                }
                stage = str(event["stage"])[:120]
                progress(
                    stages.get(stage, stage)
                    + (" · " + event["log"] if "log" in event else "")
                )
            except (ValueError, KeyError, TypeError):
                pass

    try:
        check_resources()
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        if not getattr(sys, "frozen", False):
            env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])
        outcome = run_process(
            worker_command() + ["--root", str(root), "--run", run_id],
            cwd=root,
            env=env,
            timeout=seconds + 10,
            startup_timeout=10,
            ready_line=READY,
            cancelled=cancelled,
            on_line=on_line,
            bundled_worker=True,
        )
        if outcome.returncode or store.detail(run_id)["run_status"] in {
            "queued",
            "running",
        }:
            raise RuntimeError("Worker가 결과를 기록하기 전에 종료됐습니다.")
    except Exception as exc:
        code = getattr(exc, "code", "WORKER_ERROR")
        status = "cancelled" if code == "CANCELLED" else "error"
        if store.detail(run_id)["run_status"] in {"queued", "running"}:
            store.finish_run(run_id, terminal(status, code))
        if code != "CANCELLED":
            raise
    return {"run_id": run_id, "worker_ready": ready}
