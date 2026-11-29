"""Issue a stable handoff and attach only context-matched aggregate counts."""

import uuid
import zipfile
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, model_validator

from .codec import atomic_output, canonical, digest, load_json, read_limited
from .datasets import Identifier, Strict
from .store import utc_now

SHA = Annotated[str, Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")]


class EvaluationRequest(Strict):
    protocol_version: Literal["1.0.0"]
    request_id: Identifier
    run_id: Identifier
    task_id: Identifier
    candidate_id: Identifier
    candidate_sha256: SHA
    manifest_sha256: SHA
    evaluation_set_id: Identifier
    evaluation_version: Identifier


class Aggregate(EvaluationRequest):
    evaluator_id: Identifier
    total: Annotated[int, Field(gt=0, le=2147483647)]
    passed: Annotated[int, Field(ge=0, le=2147483647)]

    @model_validator(mode="after")
    def valid_count(self):
        if self.passed > self.total:
            raise ValueError("통과 수가 전체 수보다 큽니다.")
        return self


def export_handoff(store, run_id, path):
    detail = store.detail(run_id)
    task = detail["task"]
    cid = detail.get("final_candidate_id")
    if not cid or detail["run_status"] != "completed":
        raise ValueError("확정한 최종 후보가 있는 실행을 선택하세요.")
    evaluation_set = task.get("evaluation_set")
    if not evaluation_set:
        raise ValueError("등록한 데이터셋에 평가 세트 ID와 버전이 필요합니다.")
    with store.transaction() as db:
        candidate = db.execute(
            "SELECT source,sha FROM candidates WHERE run_id=? AND candidate_id=?",
            (run_id, cid),
        ).fetchone()
        if not candidate or digest(candidate[0]) != detail["final_candidate_sha256"]:
            raise ValueError("최종 후보의 저장 해시가 일치하지 않습니다.")
        previous = db.execute(
            "SELECT request,manifest FROM requests WHERE run_id=?", (run_id,)
        ).fetchone()
        if previous:
            request, manifest = load_json(previous[0]), previous[1]
        else:
            # The published run manifest contains stable references, never raw model/vendor responses.
            manifest = canonical(
                {
                    "protocol_version": "1.0.0",
                    "run_id": run_id,
                    "mode": detail["mode"],
                    "task_id": task["task_id"],
                    "candidate_id": cid,
                    "candidate_sha256": candidate[1],
                    "dsl_id": task["dsl_id"],
                    "dsl_version": task["dsl_version"],
                    "dataset_id": task["dataset_id"],
                    "dataset_version": task["dataset_version"],
                    "dataset_manifest_sha256": task["manifest_sha256"],
                    "task_sha256": digest(canonical(task)),
                    "environment_sha256": digest(canonical(detail["environment"])),
                    "policy_sha256": digest(canonical(detail["policy"])),
                    "config_sha256": digest(canonical(detail["config"])),
                    "evidence_sha256": digest(canonical(detail["events"])),
                    "evaluation_set": evaluation_set,
                    "candidate_file": "candidate.txt",
                }
            )
            request = EvaluationRequest(
                protocol_version="1.0.0",
                request_id=str(uuid.uuid4()),
                run_id=run_id,
                task_id=task["task_id"],
                candidate_id=cid,
                candidate_sha256=candidate[1],
                manifest_sha256=digest(manifest),
                evaluation_set_id=evaluation_set["id"],
                evaluation_version=evaluation_set["version"],
            ).model_dump()
            db.execute(
                "INSERT INTO requests(request_id,run_id,request,manifest) VALUES(?,?,?,?)",
                (request["request_id"], run_id, canonical(request), manifest),
            )
            db.execute(
                "UPDATE runs SET independent_evaluation_status='REQUESTED' WHERE run_id=?",
                (run_id,),
            )
        with atomic_output(path) as out:
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as bundle:
                bundle.writestr("request.json", canonical(request))
                bundle.writestr("run-manifest.json", manifest)
                bundle.writestr("candidate.txt", candidate[0])
    return request


class EvaluationResultImporter:
    def __init__(self, store):
        self.store = store

    def load(self, path):
        data = read_limited(path, 65536)
        aggregate = Aggregate.model_validate(load_json(data)).model_dump()
        identity = {k: aggregate[k] for k in EvaluationRequest.model_fields}
        with self.store.transaction() as db:
            row = db.execute(
                "SELECT request,manifest,result FROM requests WHERE request_id=?",
                (identity["request_id"],),
            ).fetchone()
            if (
                not row
                or load_json(row["request"]) != identity
                or digest(row["manifest"]) != identity["manifest_sha256"]
            ):
                raise ValueError(
                    "평가 요청 ID, 실행 문맥, 해시 또는 평가 버전이 일치하지 않습니다."
                )
            if row["result"]:
                if load_json(row["result"]) != aggregate:
                    raise ValueError("이미 등록한 평가 결과와 내용이 다릅니다.")
                return aggregate
            receipt = {
                "source_kind": "external_file",
                "filename": Path(path).name,
                "file_sha256": digest(data),
                "received_at": utc_now(),
                "authenticated": False,
            }
            db.execute(
                "UPDATE requests SET result=?,receipt=? WHERE request_id=?",
                (canonical(aggregate), canonical(receipt), identity["request_id"]),
            )
            db.execute(
                "UPDATE runs SET independent_evaluation_status='IMPORTED' WHERE run_id=?",
                (identity["run_id"],),
            )
        return aggregate
