"""SQLite owns all internal records, including artifact bytes, in one transaction."""

import base64
import logging
import platform
import re
import sqlite3
import stat
import sys
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath, PureWindowsPath

from .codec import canonical, digest, load_json
from .datasets import DatasetRegistry

SCHEMA = """
CREATE TABLE IF NOT EXISTS datasets (
    dataset_id TEXT, version TEXT, sha TEXT NOT NULL, manifest BLOB NOT NULL, sources BLOB NOT NULL,
    PRIMARY KEY(dataset_id, version));
CREATE TABLE IF NOT EXISTS tasks (
    dataset_id TEXT, version TEXT, task_id TEXT, content_sha TEXT NOT NULL, split TEXT NOT NULL, body BLOB NOT NULL,
    PRIMARY KEY(dataset_id,version,task_id), FOREIGN KEY(dataset_id,version) REFERENCES datasets);
CREATE INDEX IF NOT EXISTS task_identity ON tasks(task_id,split);
CREATE INDEX IF NOT EXISTS task_content ON tasks(content_sha,split);
CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY, parent_run_id TEXT REFERENCES runs, kind TEXT NOT NULL, mode TEXT NOT NULL,
    task_id TEXT NOT NULL, task BLOB NOT NULL, policy BLOB NOT NULL, config BLOB NOT NULL, environment BLOB NOT NULL,
    run_status TEXT NOT NULL, created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT,
    result BLOB NOT NULL, independent_evaluation_status TEXT NOT NULL DEFAULT 'NOT_REQUESTED');
CREATE UNIQUE INDEX IF NOT EXISTS single_active_run ON runs((1)) WHERE run_status IN ('queued','running');
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs, received_at TEXT NOT NULL, event BLOB NOT NULL);
CREATE INDEX IF NOT EXISTS run_events ON events(run_id,seq);
CREATE TABLE IF NOT EXISTS candidates (
    run_id TEXT REFERENCES runs, candidate_id TEXT, sha TEXT NOT NULL, source BLOB NOT NULL,
    PRIMARY KEY(run_id,candidate_id));
CREATE TABLE IF NOT EXISTS artifacts (
    run_id TEXT REFERENCES runs, seq INTEGER REFERENCES events, logical_path TEXT NOT NULL,
    size INTEGER NOT NULL, sha TEXT NOT NULL, data BLOB NOT NULL, PRIMARY KEY(run_id,seq));
CREATE TABLE IF NOT EXISTS requests (
    request_id TEXT PRIMARY KEY, run_id TEXT UNIQUE NOT NULL REFERENCES runs, request BLOB NOT NULL,
    manifest BLOB NOT NULL, result BLOB, receipt BLOB);
"""


def utc_now():
    return datetime.now(UTC).isoformat()


def forbid_credentials(value):
    # Settings keep references to credentials in the process environment, never their values.
    if isinstance(value, dict):
        for name, child in value.items():
            if name.lower().replace("-", "_") in {
                "api_key",
                "apikey",
                "password",
                "access_token",
                "refresh_token",
                "secret",
                "authorization",
            }:
                raise ValueError("인증 정보는 프로세스 환경에서 설정하세요.")
            forbid_credentials(child)
    elif isinstance(value, list):
        for item in value:
            forbid_credentials(item)


def validate_artifact(payload):
    if not isinstance(payload, dict):
        raise ValueError("잘못된 아티팩트 레코드입니다.")
    name = payload["name"]
    if (
        not name
        or "\\" in name
        or ":" in name
        or PurePosixPath(name).is_absolute()
        or PureWindowsPath(name).drive
        or any(p in {"", ".", ".."} for p in name.split("/"))
    ):
        raise ValueError("아티팩트 상대 경로를 확인하세요.")
    encoded = payload["data_b64"]
    if not isinstance(encoded, str) or len(encoded) > 24 * 1024 * 1024:
        raise ValueError("아티팩트 크기 한도를 초과했습니다.")
    data = base64.b64decode(encoded, validate=True)
    if len(data) != payload["size"] or digest(data) != payload["sha256"]:
        raise ValueError("아티팩트의 크기 또는 해시가 일치하지 않습니다.")
    return data


def partial_verdict(db, run_id):
    """Reconstruct only the latest candidate's committed work while holding the write lock."""
    last = db.execute(
        """SELECT candidate_id, COUNT(*) OVER () AS attempts FROM candidates
        WHERE run_id=? ORDER BY rowid DESC LIMIT 1""",
        (run_id,),
    ).fetchone()
    summary = {
        "attempts": last["attempts"] if last else 0,
        "last_candidate_id": last["candidate_id"] if last else None,
        "static_verdict": "NOT_RUN",
        "public_verdict": "NOT_RUN",
        "final_candidate_id": None,
        "final_candidate_sha256": None,
    }
    if not last:
        return summary
    for row in db.execute(
        "SELECT event FROM events WHERE run_id=? ORDER BY seq DESC", (run_id,)
    ):
        event = load_json(row[0])
        if event.get("type") == "candidate":
            break
        payload = event.get("payload")
        if (
            not isinstance(payload, dict)
            or payload.get("candidate_id") != last["candidate_id"]
        ):
            continue
        if event.get("type") == "verdict":
            static = payload.get("static_verdict")
            public = payload.get("public_verdict")
            if static in {"VALID", "INVALID", "UNSUPPORTED"}:
                summary["static_verdict"] = static
            if public in {"FAIL", "INDETERMINATE"}:
                summary["public_verdict"] = public
            elif public == "PASS":
                summary["public_verdict"] = "INDETERMINATE"
            break
        if event.get("stage") == "dynamic" and event.get("type") in {
            "request",
            "response",
        }:
            summary["public_verdict"] = "INDETERMINATE"
        if event.get("stage") == "static" and event.get("type") == "response":
            if payload.get("status") == "unsupported":
                summary["static_verdict"] = "UNSUPPORTED"
            elif payload.get("status") == "ok" and payload.get("verdict") in {
                "valid",
                "invalid",
            }:
                summary["static_verdict"] = payload["verdict"].upper()
            break
    return summary


def clean_training_staging(root, run_id):
    if not re.fullmatch(r"[a-f0-9-]{36}", run_id):
        return
    directory = root / "training" / run_id
    try:
        if not directory.is_dir() or directory.resolve(strict=True) != directory:
            return
        for file in directory.glob(".recheck-????????.tmp"):
            if not re.fullmatch(r"\.recheck-[a-z0-9_]{8}\.tmp", file.name):
                continue
            status = file.lstat()
            if (
                stat.S_ISREG(status.st_mode)
                and status.st_nlink == 1
                and not (
                    getattr(status, "st_file_attributes", 0)
                    & stat.FILE_ATTRIBUTE_REPARSE_POINT
                )
            ):
                file.unlink(missing_ok=True)
    except OSError:
        logging.getLogger(__name__).warning(
            "학습 임시 파일 정리를 다음 시작으로 연기합니다 (%s).", run_id
        )


class Store:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "recheck.sqlite3"
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
        self.registry = DatasetRegistry(self)

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            yield db
        finally:
            db.close()

    @contextmanager
    def transaction(self):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.commit()
            except sqlite3.IntegrityError as exc:
                db.rollback()
                raise ValueError("중복 키 또는 참조 충돌이 발생했습니다.") from exc
            except BaseException:
                db.rollback()
                raise

    def import_dataset(self, path):
        return self.registry.register(path)

    def training_manifest(self, dataset_id, version):
        return self.registry.training_manifest(dataset_id, version)

    def datasets(self):
        with self.connection() as db:
            return [
                dict(r)
                for r in db.execute("""SELECT d.dataset_id,d.version AS dataset_version,
                d.sha AS manifest_sha256,COUNT(t.task_id) AS task_count FROM datasets d JOIN tasks t
                USING(dataset_id,version) GROUP BY d.dataset_id,d.version ORDER BY d.dataset_id,d.version""")
            ]

    def tasks(self, dataset_id, version):
        with self.connection() as db:
            dataset = db.execute(
                "SELECT manifest,sha FROM datasets WHERE dataset_id=? AND version=?",
                (dataset_id, version),
            ).fetchone()
            if not dataset:
                return []
            manifest = load_json(dataset["manifest"])
            metadata = {
                "dataset_id": dataset_id,
                "dataset_version": version,
                "manifest_sha256": dataset["sha"],
                "split_policy": manifest["split_policy"],
                "evaluation_set": manifest.get("evaluation_set"),
            }
            return [
                load_json(row["body"])
                | metadata
                | {"content_sha256": row["content_sha"]}
                for row in db.execute(
                    """SELECT body,content_sha FROM tasks WHERE dataset_id=? AND version=?
                                            ORDER BY rowid""",
                    (dataset_id, version),
                )
            ]

    def get_setting(self, key, default=None):
        with self.connection() as db:
            row = db.execute(
                "SELECT value FROM settings WHERE name=?", (key,)
            ).fetchone()
            return load_json(row[0]) if row else default

    def set_setting(self, key, value):
        forbid_credentials({key: value})
        with self.transaction() as db:
            db.execute(
                "INSERT INTO settings VALUES(?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value",
                (key, canonical(value)),
            )

    def create_run(
        self, task, policy, mode, *, parent_run_id=None, kind="pipeline", config=None
    ):
        if mode not in {"fixture", "real"}:
            raise ValueError("실행 모드를 확인하세요.")
        config = config or {}
        forbid_credentials(config)
        forbid_credentials(policy)
        run_id = str(uuid.uuid4())
        env = {
            "os": platform.platform(),
            "python": platform.python_version(),
            "architecture": platform.machine(),
            "frozen": bool(getattr(sys, "frozen", False)),
            "protocol_version": "1.0.0",
        }
        with self.transaction() as db:
            db.execute(
                """INSERT INTO runs (run_id,parent_run_id,kind,mode,task_id,task,policy,config,environment,
                run_status,created_at,result) VALUES(?,?,?,?,?,?,?,?,?,'queued',?,?)""",
                (
                    run_id,
                    parent_run_id,
                    kind,
                    mode,
                    task.get("task_id", ""),
                    canonical(task),
                    canonical(policy),
                    canonical(config),
                    canonical(env),
                    utc_now(),
                    canonical({}),
                ),
            )
        return run_id

    def start_run(self, run_id):
        with self.transaction() as db:
            if not db.execute(
                "UPDATE runs SET run_status='running',started_at=? WHERE run_id=? AND run_status='queued'",
                (utc_now(), run_id),
            ).rowcount:
                raise ValueError("작업을 시작할 수 없습니다. 현재 상태를 확인하세요.")

    def event(self, run_id, event):
        if not isinstance(event, dict):
            raise ValueError("이벤트 객체가 필요합니다.")
        with self.transaction() as db:
            if not db.execute(
                "SELECT 1 FROM runs WHERE run_id=? AND run_status='running'", (run_id,)
            ).fetchone():
                raise ValueError("실행 중인 작업만 이벤트를 기록할 수 있습니다.")
            event_type = event.get("type")
            payload = event.get("payload", {})
            data = None
            if event_type == "candidate":
                source = payload["source"].encode("utf-8")
                if payload["candidate_sha256"] != digest(source):
                    raise ValueError("후보 원본과 해시가 다릅니다.")
                db.execute(
                    "INSERT INTO candidates VALUES(?,?,?,?)",
                    (
                        run_id,
                        payload["candidate_id"],
                        payload["candidate_sha256"],
                        source,
                    ),
                )
            elif event_type == "artifact":
                data = validate_artifact(payload)
                event = dict(
                    event, payload={k: v for k, v in payload.items() if k != "data_b64"}
                )
            seq = db.execute(
                "INSERT INTO events(run_id,received_at,event) VALUES(?,?,?)",
                (run_id, utc_now(), canonical(event)),
            ).lastrowid
            if data is not None:
                db.execute(
                    "INSERT INTO artifacts VALUES(?,?,?,?,?,?)",
                    (run_id, seq, payload["name"], len(data), digest(data), data),
                )

    def finish_run(self, run_id, result):
        status = result["run_status"]
        if status not in {"completed", "cancelled", "interrupted", "blocked", "error"}:
            raise ValueError("유효한 종료 상태가 필요합니다.")
        with self.transaction() as db:
            current = db.execute(
                "SELECT run_status FROM runs WHERE run_id=?", (run_id,)
            ).fetchone()
            if not current:
                raise ValueError("작업을 찾을 수 없습니다.")
            if current[0] not in {"queued", "running"}:
                return False
            if status != "completed":
                result = result | partial_verdict(db, run_id)
            cid = result.get("final_candidate_id")
            if (
                cid
                or result.get("final_candidate_sha256")
                or result.get("public_verdict") == "PASS"
            ):
                row = db.execute(
                    "SELECT sha FROM candidates WHERE run_id=? AND candidate_id=?",
                    (run_id, cid),
                ).fetchone()
                if (
                    not row
                    or row[0] != result.get("final_candidate_sha256")
                    or status != "completed"
                    or result.get("public_verdict") != "PASS"
                    or result.get("static_verdict") != "VALID"
                ):
                    raise ValueError(
                        "최종 후보의 원본, 판정 또는 실행 문맥을 확인하세요."
                    )
            db.execute(
                "UPDATE runs SET run_status=?,finished_at=?,result=? WHERE run_id=?",
                (status, utc_now(), canonical(result), run_id),
            )
            return True

    def recover(self):
        with self.transaction() as db:
            runs = db.execute(
                "SELECT run_id FROM runs WHERE run_status IN ('queued','running')"
            ).fetchall()
            for row in runs:
                run_id = row["run_id"]
                result = partial_verdict(db, run_id) | {
                    "run_status": "interrupted",
                    "termination_reason": "APP_INTERRUPTED",
                }
                db.execute(
                    "UPDATE runs SET run_status='interrupted',finished_at=?,result=? WHERE run_id=?",
                    (utc_now(), canonical(result), run_id),
                )
            pending_cleanup = db.execute("""SELECT run_id FROM runs WHERE kind='training'
                            AND run_status IN ('interrupted','cancelled','error')""").fetchall()
        for row in pending_cleanup:
            clean_training_staging(self.root, row["run_id"])
        return len(runs)

    @staticmethod
    def _summary(row):
        result = {
            "static_verdict": "NOT_RUN",
            "public_verdict": "NOT_RUN",
            "final_candidate_id": None,
            "final_candidate_sha256": None,
            "termination_reason": None,
        } | load_json(row["result"])
        result.update(
            {
                key: row[key]
                for key in (
                    "run_id",
                    "parent_run_id",
                    "kind",
                    "mode",
                    "task_id",
                    "created_at",
                    "started_at",
                    "finished_at",
                    "run_status",
                    "independent_evaluation_status",
                )
            }
        )
        return result

    def history(self):
        with self.connection() as db:
            return [
                self._summary(r)
                for r in db.execute("""SELECT run_id,parent_run_id,kind,mode,task_id,
                created_at,started_at,finished_at,run_status,independent_evaluation_status,result
                FROM runs ORDER BY rowid DESC""")
            ]

    def detail(self, run_id):
        with self.connection() as db:
            db.execute("BEGIN")
            row = db.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                raise ValueError("작업을 찾을 수 없습니다.")
            detail = self._summary(row)
            detail.update(
                {
                    key: load_json(row[key])
                    for key in ("task", "config", "policy", "result", "environment")
                }
            )
            detail["events"] = [
                load_json(r[0])
                for r in db.execute(
                    "SELECT event FROM events WHERE run_id=? ORDER BY seq", (run_id,)
                )
            ]
            receipt = db.execute(
                "SELECT result,receipt FROM requests WHERE run_id=?", (run_id,)
            ).fetchone()
            detail["evaluation"] = (
                load_json(receipt[0]) if receipt and receipt[0] else None
            )
            detail["evaluation_receipt"] = (
                load_json(receipt[1]) if receipt and receipt[1] else None
            )
            return detail

    def export_summary(self, run_id, path):
        from .reports import export_summary

        return export_summary(self, run_id, path)

    def export_evidence(self, run_id, path):
        from .reports import export_evidence

        return export_evidence(self, run_id, path)

    def export_handoff(self, run_id, path):
        from .evaluation import export_handoff

        return export_handoff(self, run_id, path)

    def import_evaluation(self, path):
        from .evaluation import EvaluationResultImporter

        return EvaluationResultImporter(self).load(path)
