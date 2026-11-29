"""Regenerate the distributed Draft 2020-12 schemas from the strict runtime types."""

import json
from pathlib import Path

from .datasets import DatasetManifest, TrainingManifest
from .evaluation import Aggregate, EvaluationRequest


def documents():
    for name, model in [
        ("dataset-manifest", DatasetManifest),
        ("training-manifest", TrainingManifest),
        ("evaluation-request", EvaluationRequest),
        ("evaluation-result", Aggregate),
    ]:
        yield (
            f"{name}.schema.json",
            {
                "$schema": "https://json-schema.org/draft/2020-12/schema",
                **model.model_json_schema(),
            },
        )


if __name__ == "__main__":
    destination = Path(__file__).parent / "schemas"
    for filename, schema in documents():
        (destination / filename).write_text(
            json.dumps(schema, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
