import argparse
import json
import sys
from pathlib import Path

from recheck.adapters.errors import AdapterError
from recheck.adapters.model import OllamaModelAdapter
from recheck.adapters.modules import ExternalModule
from recheck.adapters.training import TrainingAdapter, check_mapping
from recheck.core.fixtures import fixture_adapters
from recheck.core.pipeline import execute
from recheck.credentials import get_key
from recheck.storage import Store

READY = "RECHECK_WORKER_READY/1"


def provider(profile):
    if not profile or not profile.get("model_id"):
        raise ValueError("먼저 모델 연결을 검사하고 등록해 주세요.")
    return OllamaModelAdapter(
        profile["base_url"],
        profile["model_id"],
        expected_digest=profile.get("digest"),
        api_key=get_key(profile["base_url"]),
    )


def terminal(status, reason):
    return {
        "run_status": status,
        "termination_reason": reason,
        "static_verdict": "NOT_RUN",
        "public_verdict": "NOT_RUN",
        "final_candidate_id": None,
        "final_candidate_sha256": None,
        "independent_evaluation_status": "NOT_REQUESTED",
    }


def execute_saved(store, root, run_id):
    job = store.detail(run_id)
    store.start_run(run_id)
    config = job["config"]

    def emit(event):
        store.event(run_id, event)
        progress = {"stage": event.get("stage", event.get("type", ""))}
        if event.get("type") == "log":
            progress["log"] = str(event["payload"].get("line", ""))[:1500]
        print(json.dumps(progress, ensure_ascii=False), flush=True)

    try:
        if job["kind"] == "training":
            manifest = store.training_manifest(
                job["task"]["dataset_id"], job["task"]["dataset_version"]
            )
            output = TrainingAdapter(config["trainer"]).run(
                manifest,
                config["base_model"],
                config["training_config"],
                config["seed"],
                job["policy"]["timeout_seconds"],
                root / "training" / run_id,
                on_line=lambda stream, line: emit(
                    {
                        "type": "log",
                        "stage": "training",
                        "payload": {"stream": stream, "line": line},
                    }
                ),
            )
            result = terminal("completed", "TRAINING_COMPLETED")
            result["training"] = output
        else:
            if job["mode"] == "fixture":
                model, static, dynamic = fixture_adapters(config["scenario"])
            else:
                model = provider(config["model"])
                if config["model"].get("checkpoint"):
                    mapping = check_mapping(
                        config["model"]["checkpoint"], model, timeout=10
                    )
                    if mapping.get("status") != "READY":
                        raise AdapterError(
                            mapping.get("reason", "CHECKPOINT_BINDING_UNVERIFIED")
                        )
                static = (
                    ExternalModule(config["static"]) if config.get("static") else None
                )
                dynamic = (
                    ExternalModule(config["dynamic"]) if config.get("dynamic") else None
                )
            result = execute(
                run_id,
                job["task"],
                job["policy"],
                model,
                static,
                dynamic,
                emit,
                lambda: False,
            )
    except Exception as exc:
        code = getattr(
            exc,
            "code",
            "CONFIGURATION" if isinstance(exc, ValueError) else "WORKER_ERROR",
        )
        emit(
            {
                "type": "error",
                "stage": "error",
                "payload": {"code": code, "message": str(exc)[:500]},
            }
        )
        blocked = {
            "CONFIGURATION",
            "NOT_CONFIGURED",
            "ARTIFACT_CHANGED",
            "MODEL_CHANGED",
            "MODEL_NOT_INSTALLED",
            "MODEL_IDENTITY_UNKNOWN",
            "CHECKPOINT_BINDING_UNVERIFIED",
            "CONVERSION_OR_OTHER_PROVIDER_REQUIRED",
            "UNSUPPORTED",
        }
        result = terminal("blocked" if code in blocked else "error", code)
    store.finish_run(run_id, result)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--run", required=True)
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf8", errors="replace")
    sys.stderr.reconfigure(encoding="utf8", errors="replace")
    print(READY, flush=True)
    execute_saved(Store(args.root), args.root, args.run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
