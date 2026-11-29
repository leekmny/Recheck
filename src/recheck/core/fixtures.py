"""Labelled synthetic test doubles. They compare fixture tokens and never evaluate source."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from recheck.adapters.errors import AdapterError
from recheck.contracts.protocol import canonical, digest, linked_fields
from recheck.resources import resource_root

SCENARIOS = (
    "repair",
    "static_fail",
    "public_fail",
    "budget",
    "repeat",
    "slow",
    "timeout",
    "pass",
)


def fixture_task():
    manifest = json.loads((resource_root() / "examples" / "demo.json").read_bytes())
    (problem,) = [task for task in manifest["tasks"] if task["task_id"] == "demo-task"]
    return {
        **problem,
        **{
            k: manifest[k]
            for k in ("dataset_id", "dataset_version", "split_policy", "evaluation_set")
        },
        "manifest_sha256": digest(canonical(manifest)),
    }


class FixtureModelAdapter:
    def __init__(self, scenario):
        if scenario not in SCENARIOS:
            raise ValueError("unknown fixture scenario")
        self.scenario = scenario
        self.calls = 0

    def check(self, timeout):
        return {
            "status": "READY",
            "model_id": "fixture-model",
            "digest": None,
            "fixture": True,
            "scenario": self.scenario,
        }

    def generate(self, prompt, *, options, timeout, cancelled):
        self.calls += 1
        if self.scenario in {"slow", "timeout"}:
            duration = min(timeout, 20 if self.scenario == "slow" else 0.15)
            until = time.monotonic() + duration
            while time.monotonic() < until:
                if cancelled():
                    raise AdapterError("CANCELLED")
                time.sleep(min(0.02, max(0, until - time.monotonic())))
            if self.scenario == "timeout" or duration >= timeout:
                raise AdapterError("TIMEOUT")
        samples = {
            "repair": ["fixture:syntax-error", "fixture:wrong", "fixture:identity"],
            "static_fail": ["fixture:syntax-error"],
            "public_fail": ["fixture:wrong"],
            "budget": [f"fixture:wrong-{self.calls}"],
            "repeat": ["fixture:wrong"],
            "pass": ["fixture:identity"],
            "slow": ["fixture:identity"],
        }[self.scenario]
        source = samples[min(self.calls, len(samples)) - 1]
        return {
            "source": source,
            "raw": {"fixture": True, "content": source},
            "metadata": {
                "output_tokens": 1,
                "model_id": "fixture-model",
                "fixture": True,
            },
        }


class FixtureModule:
    def __init__(self, stage):
        self.stage = stage

    def check(self, task):
        if (task["dsl_id"], task["dsl_version"]) != ("fixture-only", "1"):
            raise AdapterError("UNSUPPORTED")
        executable = (
            Path(sys.executable) if getattr(sys, "frozen", False) else Path(__file__)
        )
        return {
            "adapter_id": "fixture-" + self.stage,
            "adapter_version": "1",
            "adapter_sha256": digest(executable.read_bytes()),
        }

    def invoke(self, request, **kwargs):
        common = {
            **linked_fields(request),
            "status": "ok",
            "elapsed_ms": 0.0,
            "artifacts": [],
        }
        source = request["source"]
        if self.stage == "static":
            invalid = source == "fixture:syntax-error"
            diagnostics = (
                [{"code": "FIXTURE_SYNTAX", "message": "합성 문법 오류", "line": 1}]
                if invalid
                else []
            )
            return {
                **common,
                "verdict": "invalid" if invalid else "valid",
                "diagnostics": diagnostics,
            }
        match = source == "fixture:identity"
        return {
            **common,
            "results": [
                {
                    "id": ex["id"],
                    "status": "ok",
                    "actual": ex["expected"] if match else None,
                    "comparison": "match" if match else "mismatch",
                    "elapsed_ms": 0.0,
                }
                for ex in request["task"]["public_examples"]
            ],
        }


def fixture_adapters(scenario="repair"):
    return (
        FixtureModelAdapter(scenario),
        FixtureModule("static"),
        FixtureModule("dynamic"),
    )
