from copy import deepcopy
from hashlib import sha256

import pytest

from recheck.contracts.protocol import (
    ContractError,
    canonical,
    check_bundled_schemas,
    validated_request,
)
from recheck.core.fixtures import fixture_adapters, fixture_task
from recheck.core.pipeline import execute


def run(scenario="repair", task=None, policy=None, alter=None, cancelled=lambda: False):
    events = []
    model, static, dynamic = fixture_adapters(scenario)
    if alter:
        original = dynamic.invoke

        def invoke(request, **kwargs):
            response = original(request, **kwargs)
            alter(response, request)
            return response

        dynamic.invoke = invoke
    result = execute(
        "test-run",
        fixture_task() if task is None else task,
        policy or {},
        model,
        static,
        dynamic,
        events.append,
        cancelled,
    )
    return result, events


def test_repair_preserves_individual_evidence_and_final_verdict():
    result, events = run()
    assert result["attempts"] == 3
    assert (
        result["run_status"],
        result["static_verdict"],
        result["public_verdict"],
    ) == ("completed", "VALID", "PASS")
    candidates = [e["payload"] for e in events if e["type"] == "candidate"]
    assert candidates[1]["parent_candidate_id"] == candidates[0]["candidate_id"]
    assert (
        result["final_candidate_sha256"]
        == sha256(candidates[-1]["source"].encode()).hexdigest()
    )
    assert candidates[-1]["feedback"] and candidates[-1]["diff"]
    requests = [e["payload"] for e in events if e["type"] == "request"]
    for e in events:
        if e["type"] == "response":
            response = e["payload"]
            (request,) = [
                r for r in requests if r["request_id"] == response["request_id"]
            ]
            assert response["request_sha256"] == sha256(canonical(request)).hexdigest()


def test_static_rejection_never_runs_dynamic():
    result, events = run("static_fail", policy={"max_candidates": 1})
    assert result["public_verdict"] == "NOT_RUN"
    assert result["static_verdict"] == "INVALID"
    assert result["termination_reason"] == "CANDIDATE_BUDGET"
    assert not any(e["type"] == "request" and e["stage"] == "dynamic" for e in events)


@pytest.mark.parametrize("expiry_event", ["response", "verdict"])
def test_deadline_at_public_verdict_commit(monkeypatch, expiry_event):
    now = 0.0
    monkeypatch.setattr("recheck.core.pipeline.time.monotonic", lambda: now)
    events = []

    def emit(event):
        nonlocal now
        events.append(event)
        if event["type"] == expiry_event and event["stage"] in {"dynamic", "review"}:
            now = 2.0

    result = execute(
        "deadline",
        fixture_task(),
        {"timeout_seconds": 1},
        *fixture_adapters("pass"),
        emit,
        lambda: False,
    )
    published = [e["payload"] for e in events if e["type"] == "verdict"]
    if expiry_event == "response":
        assert result["termination_reason"] == "TIME_BUDGET"
        assert result["public_verdict"] == "INDETERMINATE"
        assert result["final_candidate_id"] is None
        assert not published
    else:
        assert result["termination_reason"] == "PUBLIC_PASSED"
        (candidate,) = [e["payload"] for e in events if e["type"] == "candidate"]
        assert published[0]["public_verdict"] == result["public_verdict"] == "PASS"
        assert result["final_candidate_id"] == candidate["candidate_id"]
        assert result["final_candidate_sha256"] == candidate["candidate_sha256"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("candidate_id", "other"),
        ("candidate_sha256", "f" * 64),
        ("run_id", "other"),
        ("attempt_id", "other"),
        ("request_id", "other"),
        ("request_sha256", "e" * 64),
        ("protocol_version", "0.7.0"),
        ("adapter_version", "9.1"),
    ],
)
def test_reject_mismatched_response(field, value):
    result, _ = run("pass", alter=lambda res, req: res.update({field: value}))
    assert result["run_status"] == "error"
    assert result["termination_reason"] == "CONTRACT_ERROR"
    assert result["final_candidate_id"] is None


@pytest.mark.parametrize(
    "mutate",
    [
        lambda rows: rows.clear(),
        lambda rows: rows.append(deepcopy(rows[0])),
        lambda rows: rows[0].update(id="unplanned"),
        lambda rows: rows[0].update(comparison="unavailable"),
        lambda rows: rows[0].update(status="error"),
        lambda rows: rows[0].pop("actual"),
    ],
)
def test_invalid_public_evidence(mutate):
    result, _ = run("pass", alter=lambda res, req: mutate(res["results"]))
    assert result["public_verdict"] != "PASS" and not result["final_candidate_id"]
    assert result["attempts"] == 1


def test_empty_examples_and_unconfigured():
    task = fixture_task()
    task["public_examples"] = []
    result, _ = run(task=task)
    assert result["run_status"] == "blocked" and not result["final_candidate_id"]
    model, static, _dynamic = fixture_adapters("pass")
    result = execute(
        "other", fixture_task(), {}, model, static, None, lambda _: None, lambda: False
    )
    assert result["termination_reason"] == "NOT_CONFIGURED"
    assert result["attempts"] == 0


def test_stop_policies():
    assert run("budget", policy={"max_candidates": 2})[0]["attempts"] == 2
    assert run("repeat")[0]["termination_reason"] == "REPEATED_FAILURE"
    assert (
        run("slow", policy={"timeout_seconds": 0.08})[0]["termination_reason"]
        == "TIME_BUDGET"
    )
    assert run(cancelled=lambda: True)[0]["run_status"] == "cancelled"
    assert (
        run("budget", policy={"max_tokens": 1})[0]["termination_reason"]
        == "TOKEN_BUDGET"
    )
    assert (
        run("budget", policy={"repeat_on": "feedback", "repeat_limit": 2})[0][
            "termination_reason"
        ]
        == "REPEATED_FAILURE"
    )


def test_candidate_time_limit_can_be_repaired_but_protocol_timeout_stops():
    calls = 0

    def alter(res, req):
        nonlocal calls
        calls += 1
        if calls == 1:
            res["results"][0].update(
                status="time_limit",
                comparison="unavailable",
                limit_reason="time",
                actual=None,
            )

    result, events = run("pass", alter=alter)
    assert result["public_verdict"] == "PASS" and result["attempts"] == 2
    assert any(
        "time_limit" in e["payload"]["prompt"]
        for e in events
        if e["type"] == "generation_request"
    )
    result, _ = run("timeout")
    assert result["termination_reason"] == "TIMEOUT" and result["attempts"] == 0


@pytest.mark.parametrize(
    "status,verdict,reason",
    [
        ("unsupported", "unsupported", "UNSUPPORTED"),
        ("error", "unavailable", "MODULE_ERROR"),
        ("ok", "unsupported", "CONTRACT_ERROR"),
        ("unsupported", "valid", "CONTRACT_ERROR"),
    ],
)
def test_static_module_status_and_verdict(status, verdict, reason):
    model, static, dynamic = fixture_adapters("pass")
    original = static.invoke
    static.invoke = lambda *a, **kw: (
        original(*a, **kw) | {"status": status, "verdict": verdict}
    )
    result = execute(
        "case",
        fixture_task(),
        {},
        model,
        static,
        dynamic,
        lambda _: None,
        lambda: False,
    )
    assert (
        result["termination_reason"] == reason and result["public_verdict"] == "NOT_RUN"
    )


def test_static_proof_and_source_bound_to_request():
    _, events = run("pass")
    (req,) = [
        e["payload"]
        for e in events
        if e["type"] == "request" and e["stage"] == "dynamic"
    ]
    with pytest.raises(ContractError):
        validated_request(req | {"source": "different"})
    with pytest.raises(ContractError):
        validated_request(
            req
            | {
                "static_evidence": req["static_evidence"]
                | {"candidate_sha256": "e" * 64}
            }
        )


def test_shipped_schema_readback(tmp_path):
    check_bundled_schemas()
    with pytest.raises(RuntimeError):
        check_bundled_schemas(tmp_path)


def test_unknown_token_use_conservatively_charged():
    model, static, dynamic = fixture_adapters("budget")
    original = model.generate

    def generate(*args, **kwargs):
        result = original(*args, **kwargs)
        result["metadata"]["output_tokens"] = None
        return result

    model.generate = generate
    result = execute(
        "budget",
        fixture_task(),
        {"max_tokens": 3, "tokens_per_candidate": 2},
        model,
        static,
        dynamic,
        lambda _: None,
        lambda: False,
    )
    assert result["termination_reason"] == "TOKEN_BUDGET" and result["attempts"] == 2


def test_prompt_allowlist_and_feedback():
    task = dict(
        fixture_task(),
        aggregate={"score": "TEST_PRIVATE_SCORE"},
        private="TEST_CREDENTIAL",
    )
    result, events = run(task=task)
    assert result["public_verdict"] == "PASS"
    prompts = [
        e["payload"]["prompt"] for e in events if e["type"] == "generation_request"
    ]
    assert all(
        "TEST_PRIVATE_SCORE" not in p and "TEST_CREDENTIAL" not in p for p in prompts
    )
    assert "FIXTURE_SYNTAX" in prompts[1]
    assert "mismatch" in prompts[2]
