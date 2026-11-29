import csv
import io
import re
import zipfile
from pathlib import Path

from .codec import atomic_output, canonical, digest

ENUMS = {
    "mode": {"fixture", "real"},
    "kind": {"pipeline", "training", "train"},
    "run_status": {
        "queued",
        "running",
        "completed",
        "cancelled",
        "interrupted",
        "blocked",
        "error",
    },
    "static_verdict": {"VALID", "INVALID", "UNSUPPORTED", "NOT_RUN"},
    "public_verdict": {"PASS", "FAIL", "NOT_RUN", "INDETERMINATE"},
    "independent_evaluation_status": {"NOT_REQUESTED", "REQUESTED", "IMPORTED"},
    "termination_reason": set(
        """PUBLIC_PASSED CANDIDATE_BUDGET TOKEN_BUDGET TIME_BUDGET REPEATED_FAILURE
        CANCELLED NOT_CONFIGURED UNSUPPORTED MODULE_ERROR CONTRACT_ERROR NO_PUBLIC_EXAMPLES MODEL_CHANGED
        CONNECTION_FAILED MODEL_NOT_INSTALLED TIMEOUT STARTUP_TIMEOUT STARTUP_FAILED PROVIDER_ERROR
        INVALID_RESPONSE ARTIFACT_CHANGED INVALID_POLICY INVALID_TASK ADAPTER_ERROR APP_INTERRUPTED
        TRAINING_COMPLETED TRAINER_FAILED WORKER_ERROR LOG_CALLBACK_FAILED CLEANUP_TIMEOUT
        INVALID_INTERPRETER CONVERSION_OR_OTHER_PROVIDER_REQUIRED MODEL_IDENTITY_UNKNOWN
        CHECKPOINT_BINDING_UNVERIFIED PROVIDER_MAPPING_REQUIRED INVALID_ARTIFACT CONFIGURATION""".split()
    ),
}


def export_summary(store, run_id, path):
    detail = store.detail(run_id)
    report = {
        "run_id": run_id,
        "created_at": detail["created_at"],
        "started_at": detail["started_at"],
        "finished_at": detail["finished_at"],
    }
    for key, allowed in ENUMS.items():
        value = detail.get(key)
        report[key] = (
            value if isinstance(value, str) and value in allowed else "UNKNOWN"
        )
    for key in ("task_id", "final_candidate_id", "last_candidate_id"):
        value = detail.get(key)
        report[key] = (
            value
            if isinstance(value, str)
            and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}", value)
            else None
        )
    sha = detail.get("final_candidate_sha256")
    report["final_candidate_sha256"] = (
        sha if isinstance(sha, str) and re.fullmatch("[a-f0-9]{64}", sha) else None
    )
    attempts = detail["result"].get("attempts")
    report["attempts"] = attempts if type(attempts) is int and attempts >= 0 else None
    aggregate = detail["evaluation"]
    if aggregate:
        report.update(
            evaluation_total=aggregate["total"], evaluation_passed=aggregate["passed"]
        )
    suffix = Path(path).suffix.lower()
    if suffix == ".json":
        data = canonical(report)
    elif suffix == ".csv":
        buffer = io.StringIO(newline="")
        writer = csv.DictWriter(buffer, fieldnames=list(report))
        writer.writeheader()
        writer.writerow(report)
        data = buffer.getvalue().encode("utf-8-sig")
    else:
        raise ValueError("확장자는 .json 또는 .csv여야 합니다.")
    with atomic_output(path) as out:
        out.write(data)
    return report


def export_evidence(store, run_id, path):
    detail = store.detail(run_id)
    if detail["run_status"] in {"running", "queued"}:
        raise ValueError("작업이 끝난 뒤 재현 자료를 내보낼 수 있습니다.")
    files = {}
    with atomic_output(path) as out:
        with (
            zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as bundle,
            store.connection() as db,
        ):

            def put(name, data):
                files[name] = {"size": len(data), "sha256": digest(data)}
                bundle.writestr(name, data)

            put("run.json", canonical(detail))
            for row in db.execute(
                "SELECT seq,sha,data FROM artifacts WHERE run_id=? ORDER BY seq",
                (run_id,),
            ):
                if digest(row["data"]) != row["sha"]:
                    raise ValueError("보관한 아티팩트 해시가 다릅니다.")
                put(f"artifacts/{row['seq']}-{row['sha']}.bin", row["data"])
            dataset = db.execute(
                "SELECT manifest,sources FROM datasets WHERE dataset_id=? AND version=?",
                (
                    detail["task"].get("dataset_id"),
                    detail["task"].get("dataset_version"),
                ),
            ).fetchone()
            if dataset:
                put("public-dataset.json", dataset["manifest"])
                put("dataset-source-hashes.json", dataset["sources"])
            bundle.writestr("inventory.json", canonical(files))
