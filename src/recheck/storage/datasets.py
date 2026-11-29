"""Public dataset registration and an independent projection for external trainers."""

from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from .codec import canonical, digest, load_json, read_limited

Identifier = Annotated[
    str, Field(min_length=1, max_length=96, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
]
Description = Annotated[str, Field(min_length=1, max_length=65536)]
Split = Literal["train", "dev", "evaluation"]
MAX_DATASET = 32 * 1024 * 1024


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Identity(Strict):
    id: Identifier
    version: Identifier


class Example(Strict):
    id: Identifier
    input: JsonValue
    expected: JsonValue


class Constraints(Strict):
    input_type: str | None = None
    output_type: str | None = None
    rules: list[str] | None = None


class TrainingTask(Strict):
    task_id: Identifier
    split: Literal["train", "dev"]
    description: Description
    dsl_id: Identifier
    dsl_version: Identifier
    constraints: Constraints = Field(default_factory=Constraints)
    public_examples: list[Example]

    @model_validator(mode="after")
    def unique_examples(self):
        if len({e.id for e in self.public_examples}) != len(self.public_examples):
            raise ValueError("공개 예시 ID가 중복됩니다.")
        return self


class DatasetTask(TrainingTask):
    split: Split
    source: Description


class DatasetManifest(Strict):
    protocol_version: Literal["1.0.0"]
    dataset_id: Identifier
    dataset_version: Identifier
    split_policy: Identity
    evaluation_set: Identity | None = None
    tasks: Annotated[list[DatasetTask], Field(min_length=1)]


class TrainingManifest(Strict):
    protocol_version: Literal["1.0.0"]
    dataset_id: Identifier
    dataset_version: Identifier
    split_policy: Identity
    tasks: Annotated[list[TrainingTask], Field(min_length=1)]


def validate_training_manifest(value):
    return normalized(TrainingManifest.model_validate(value))


def normalized(model):
    # A JSON null can be a valid example input or expected output.
    value = model.model_dump()
    for row in value.get("tasks", []):
        row["constraints"] = {
            k: v for k, v in row["constraints"].items() if v is not None
        }
    if "evaluation_set" in value and value["evaluation_set"] is None:
        del value["evaluation_set"]
    return value


def _parse_manifest(path):
    path = Path(path)
    data = read_limited(path, MAX_DATASET)
    source_hashes = {"manifest": digest(data)}
    if path.suffix.lower() == ".jsonl":
        lines = [load_json(line) for line in data.splitlines() if line.strip()]
        if not lines or not isinstance(lines[0], dict) or "tasks" in lines[0]:
            raise ValueError("첫 JSONL 행에 데이터셋 메타데이터가 필요합니다.")
        obj = dict(lines[0], tasks=lines[1:])
    else:
        obj = load_json(data)
    if isinstance(obj, dict) and "tasks_file" in obj:
        name = obj.pop("tasks_file")
        if (
            not isinstance(name, str)
            or Path(name).name != name
            or ":" in name
            or "/" in name
            or "\\" in name
            or Path(name).suffix.lower() not in {".json", ".jsonl"}
            or "tasks" in obj
        ):
            raise ValueError("같은 폴더의 JSON/JSONL 파일 이름이 필요합니다.")
        sibling = path.parent / name
        if sibling.is_symlink() or sibling.is_junction() or not sibling.is_file():
            raise ValueError("작업 파일은 일반 파일이어야 합니다.")
        task_bytes = read_limited(sibling, MAX_DATASET)
        source_hashes["tasks_file"] = digest(task_bytes)
        obj["tasks"] = (
            [load_json(line) for line in task_bytes.splitlines() if line.strip()]
            if sibling.suffix.lower() == ".jsonl"
            else load_json(task_bytes)
        )
    return normalized(DatasetManifest.model_validate(obj)), source_hashes


def _content_hash(row):
    values = {
        k: row[k] for k in ("dsl_id", "dsl_version", "description", "constraints")
    }
    # Relabeling or reordering public examples does not change task content.
    examples = [
        {k: e[k] for k in ("input", "expected")} for e in row["public_examples"]
    ]
    values["public_examples"] = sorted(examples, key=canonical)
    return digest(canonical(values))


class DatasetRegistry:
    def __init__(self, store):
        self.store = store

    def register(self, path):
        manifest, sources = _parse_manifest(path)
        encoded = canonical(manifest)
        sha = digest(encoded)
        key = (manifest["dataset_id"], manifest["dataset_version"])
        with self.store.transaction() as db:
            prev = db.execute(
                "SELECT sha FROM datasets WHERE dataset_id=? AND version=?", key
            ).fetchone()
            if prev is not None:
                if prev[0] != sha:
                    raise ValueError("등록한 데이터셋 ID·버전의 내용이 변경되었습니다.")
            else:
                db.execute(
                    "INSERT INTO datasets VALUES(?,?,?,?,?)",
                    (*key, sha, encoded, canonical(sources)),
                )
                for row in manifest["tasks"]:
                    content_hash = _content_hash(row)
                    args = (row["task_id"], content_hash, row["split"])
                    conflict = db.execute(
                        """SELECT task_id FROM tasks WHERE
                        (task_id=? OR content_sha=?) AND split<>? LIMIT 1""",
                        args,
                    ).fetchone()
                    if conflict:
                        raise ValueError(
                            f"분할 사이에 중복 작업이 있습니다: {conflict[0]}"
                        )
                    db.execute(
                        "INSERT INTO tasks VALUES(?,?,?,?,?,?)",
                        (*key, *args, canonical(row)),
                    )
        return {
            "dataset_id": key[0],
            "dataset_version": key[1],
            "manifest_sha256": sha,
            "task_count": len(manifest["tasks"]),
        }

    def training_manifest(self, dataset_id, version):
        with self.store.connection() as db:
            rec = db.execute(
                "SELECT manifest FROM datasets WHERE dataset_id=? AND version=?",
                (dataset_id, version),
            ).fetchone()
        if not rec:
            raise ValueError("등록한 데이터셋을 찾을 수 없습니다.")
        original = load_json(rec[0])
        selected = [
            {k: t[k] for k in TrainingTask.model_fields}
            for t in original["tasks"]
            if t["split"] in ("train", "dev")
        ]
        return validate_training_manifest(
            {
                k: original[k]
                for k in (
                    "dataset_id",
                    "dataset_version",
                    "protocol_version",
                    "split_policy",
                )
            }
            | {"tasks": selected}
        )
