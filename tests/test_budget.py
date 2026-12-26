"""iteration 5: default-open budgets, usage accumulation, cancellation and resume."""

import json
import types
import time

import pytest
from langchain_core.messages import AIMessage

import promise_pi.runtime.engine as engine_module
from promise_pi.runtime.engine import Engine
from promise_pi.store import (
    connect,
    create_session,
    create_turn,
    get_task,
    get_tool_call,
    init_db,
    list_events,
    request_cancel,
    transaction,
)


_ENV_NAMES = (
    "PROMISE_MAX_MODEL_CALLS",
    "PROMISE_MAX_STEPS",
    "PROMISE_MAX_TOKENS",
    "PROMISE_MAX_COST_CENTS",
    "PROMISE_MAX_RUNTIME",
    "PROMISE_STAGNATION_REPEAT",
    "PROMISE_COST_INPUT_CENTS_PER_1K",
    "PROMISE_COST_OUTPUT_CENTS_PER_1K",
)


@pytest.fixture(autouse=True)
def _clear_budget_env(monkeypatch):
    for name in _ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def conn(tmp_path):
    path = tmp_path / "promise.db"
    init_db(path)
    connection = connect(path)
    try:
        yield connection
    finally:
        connection.close()


def _make_task(conn, task_id="t1"):
    with transaction(conn):
        create_session(conn, "s1")
        create_turn(conn, task_id, "s1", "fix tests", "/workspace")


def _engine(conn, tmp_path, model, tools_map=None, **kwargs):
    return Engine(
        conn,
        model,
        tools_map or {},
        db_path=tmp_path / "promise.db",
        worker_id="w1",
        lease_seconds=30,
        **kwargs,
    )


class FakeModel:
    def __init__(self, replies, action=None):
        self.replies = list(replies)
        self.calls = []
        self.action = action

    def invoke(self, messages):
        self.calls.append(list(messages))
        if self.action is not None:
            self.action()
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply


class RecordingTool:
    def __init__(self, action=None):
        self.calls = []
        self.action = action

    def invoke(self, args):
        self.calls.append(dict(args))
        if self.action is not None:
            self.action(args)
        return "ok"


def _call(call_id, path="a", name="read"):
    return {"name": name, "args": {"path": path}, "id": call_id}


def _tool_reply(call_id, path="a", **kwargs):
    return AIMessage(content="", tool_calls=[_call(call_id, path)], **kwargs)


def _usage(tokens_in, tokens_out):
    return {
        "input_tokens": tokens_in,
        "output_tokens": tokens_out,
        "total_tokens": tokens_in + tokens_out,
    }


def _events(conn):
    return list_events(conn, task_id="t1")


def _budget_event(conn):
    events = [event for event in _events(conn) if event["event_type"] == "budget_exceeded"]
    assert len(events) == 1
    return json.loads(events[0]["data_json"])


def test_default_budget_is_open(conn, tmp_path):
    _make_task(conn)
    tool = RecordingTool()
    model = FakeModel(
        [_tool_reply(f"c{index}", f"f{index}") for index in range(20)]
        + [AIMessage(content="done")]
    )

    result = _engine(conn, tmp_path, model, {"read": tool}).run_to_completion("t1")

    assert result.kind == "paused"
    assert result.reason == "approval_required"
    assert result.answer == "done"
    assert len(model.calls) == 21
    assert len(tool.calls) == 20
    assert get_task(conn, "t1")["model_calls"] == 21


def test_max_model_calls_pauses_at_next_model_request(conn, tmp_path):
    _make_task(conn)
    tool = RecordingTool()
    model = FakeModel(
        [_tool_reply("c1", "a"), _tool_reply("c2", "b"), _tool_reply("c3", "c")]
    )

    result = _engine(
        conn, tmp_path, model, {"read": tool}, max_model_calls=3
    ).run_to_completion("t1")

    assert result.kind == "paused"
    assert result.reason == "budget"
    assert result.budget_kind == "model_calls"
    assert len(model.calls) == 3
    assert len(tool.calls) == 3
    assert get_task(conn, "t1")["model_calls"] == 3
    assert _budget_event(conn)["kind"] == "model_calls"


def test_max_steps_pauses_before_next_model_request(conn, tmp_path):
    _make_task(conn)
    tool = RecordingTool()
    model = FakeModel([_tool_reply("c1"), AIMessage(content="done")])

    result = _engine(
        conn, tmp_path, model, {"read": tool}, max_steps=1
    ).run_to_completion("t1")

    assert result.kind == "paused"
    assert result.reason == "budget"
    assert result.budget_kind == "steps"
    assert len(model.calls) == 1
    assert get_task(conn, "t1")["step_count"] == 1
    assert _budget_event(conn)["kind"] == "steps"


def test_token_budget_uses_committed_usage(conn, tmp_path):
    _make_task(conn)
    tool = RecordingTool()
    model = FakeModel([
        _tool_reply("c1", usage_metadata=_usage(6, 5))
    ])

    result = _engine(
        conn, tmp_path, model, {"read": tool}, max_tokens=10
    ).run_to_completion("t1")

    assert result.kind == "paused"
    assert result.reason == "budget"
    assert result.budget_kind == "tokens"
    task = get_task(conn, "t1")
    assert (task["tokens_in"], task["tokens_out"]) == (6, 5)
    assert _budget_event(conn)["kind"] == "tokens"


def test_final_answer_over_token_budget_is_not_discarded(conn, tmp_path):
    _make_task(conn)
    model = FakeModel([
        AIMessage(
            content="done",
            usage_metadata=_usage(5, 5),
        )
    ])

    result = _engine(conn, tmp_path, model, max_tokens=1).run_to_completion("t1")

    assert result.kind == "paused"
    assert result.reason == "approval_required"
    assert result.answer == "done"
    assert get_task(conn, "t1")["tokens_in"] == 5


def test_cost_budget_and_combined_half_up_rounding(conn, tmp_path):
    _make_task(conn)
    tool = RecordingTool()
    model = FakeModel([
        _tool_reply(
            "c1",
            usage_metadata=_usage(500, 500),
        )
    ])

    result = _engine(
        conn,
        tmp_path,
        model,
        {"read": tool},
        max_cost_cents=2,
        cost_input_cents_per_1k=1,
        cost_output_cents_per_1k=2,
    ).run_to_completion("t1")

    assert result.kind == "paused"
    assert result.reason == "budget"
    assert result.budget_kind == "cost_cents"
    assert get_task(conn, "t1")["cost_cents"] == 2
    assert _budget_event(conn)["kind"] == "cost_cents"


def test_cost_rounds_combined_input_and_output_once(conn, tmp_path):
    _make_task(conn)
    model = FakeModel([
        AIMessage(
            content="done",
            usage_metadata=_usage(500, 500),
        )
    ])

    result = _engine(
        conn,
        tmp_path,
        model,
        cost_input_cents_per_1k=1,
        cost_output_cents_per_1k=1,
    ).run_to_completion("t1")

    # 500/1000 + 500/1000 = 1.0 cent. Separate rounding would incorrectly give 2.
    assert result.reason == "approval_required"
    assert get_task(conn, "t1")["cost_cents"] == 1


def test_runtime_budget(conn, tmp_path, monkeypatch):
    _make_task(conn)
    now = [0.0]
    fake_time = types.SimpleNamespace(
        monotonic=lambda: now[0],
        perf_counter=time.perf_counter,
    )
    monkeypatch.setattr(engine_module, "time", fake_time)

    def advance(_args):
        now[0] = 2.0

    tool = RecordingTool(action=advance)
    model = FakeModel([_tool_reply("c1")])
    result = _engine(
        conn, tmp_path, model, {"read": tool}, max_runtime=1
    ).run_to_completion("t1")

    assert result.kind == "paused"
    assert result.reason == "budget"
    assert result.budget_kind == "runtime"
    assert _budget_event(conn)["kind"] == "runtime"


def test_usage_accumulates_across_replies(conn, tmp_path):
    _make_task(conn)
    tool = RecordingTool()
    model = FakeModel([
        _tool_reply("c1", usage_metadata=_usage(100, 20)),
        AIMessage(
            content="done",
            usage_metadata=_usage(50, 10),
        ),
    ])

    result = _engine(
        conn,
        tmp_path,
        model,
        {"read": tool},
        cost_input_cents_per_1k=10,
        cost_output_cents_per_1k=20,
    ).run_to_completion("t1")

    assert result.answer == "done"
    task = get_task(conn, "t1")
    assert (task["tokens_in"], task["tokens_out"]) == (150, 30)
    assert task["cost_cents"] == 2


def test_usage_falls_back_to_response_metadata(conn, tmp_path):
    _make_task(conn)
    model = FakeModel([
        AIMessage(
            content="done",
            response_metadata={
                "token_usage": {"prompt_tokens": 7, "completion_tokens": 3}
            },
        )
    ])

    result = _engine(conn, tmp_path, model).run_to_completion("t1")

    assert result.answer == "done"
    task = get_task(conn, "t1")
    assert (task["tokens_in"], task["tokens_out"]) == (7, 3)


def test_missing_usage_does_not_accumulate(conn, tmp_path):
    _make_task(conn)
    model = FakeModel([AIMessage(content="done")])

    result = _engine(conn, tmp_path, model).run_to_completion("t1")

    assert result.answer == "done"
    task = get_task(conn, "t1")
    assert (task["tokens_in"], task["tokens_out"], task["cost_cents"]) == (0, 0, 0)


def test_invalid_reply_does_not_commit_usage(conn, tmp_path):
    _make_task(conn)
    model = FakeModel([
        AIMessage(
            content="cut",
            response_metadata={"finish_reason": "length"},
            usage_metadata=_usage(5, 5),
        )
    ])

    result = _engine(conn, tmp_path, model).run_to_completion("t1")

    assert result.kind == "failed"
    assert result.reason == "invalid_reply"
    task = get_task(conn, "t1")
    assert task["model_calls"] == 1
    assert (task["tokens_in"], task["tokens_out"]) == (0, 0)
    assert "model_replied" not in {event["event_type"] for event in _events(conn)}


def test_cross_connection_cancel_during_model_call(conn, tmp_path):
    _make_task(conn)
    db_path = tmp_path / "promise.db"

    def cancel():
        other = connect(db_path)
        try:
            with transaction(other):
                assert request_cancel(other, "t1") is True
        finally:
            other.close()

    model = FakeModel(
        [
            AIMessage(
                content="done",
                usage_metadata=_usage(5, 5),
            )
        ],
        action=cancel,
    )

    result = _engine(conn, tmp_path, model).run_to_completion("t1")

    assert result.kind == "cancelled"
    assert result.reason == "cancelled"
    task = get_task(conn, "t1")
    assert task["status"] == "cancelled"
    assert task["model_calls"] == 1
    assert (task["tokens_in"], task["tokens_out"]) == (0, 0)
    assert "turn_cancelled" in {event["event_type"] for event in _events(conn)}
    assert "model_replied" not in {event["event_type"] for event in _events(conn)}


def test_cross_connection_cancel_during_tool_keeps_receipt(conn, tmp_path):
    _make_task(conn)
    db_path = tmp_path / "promise.db"

    def cancel(_args):
        other = connect(db_path)
        try:
            with transaction(other):
                assert request_cancel(other, "t1") is True
        finally:
            other.close()

    tool = RecordingTool(action=cancel)
    model = FakeModel([_tool_reply("c1")])

    result = _engine(conn, tmp_path, model, {"read": tool}).run_to_completion("t1")

    assert result.kind == "cancelled"
    assert result.reason == "cancelled"
    assert get_task(conn, "t1")["status"] == "cancelled"
    call = get_tool_call(conn, "t1", 0, "c1")
    assert call["status"] == "success"
    assert call["receipt_json"] == "ok"
    assert "tool_finished" in {event["event_type"] for event in _events(conn)}
    assert "turn_cancelled" in {event["event_type"] for event in _events(conn)}


def test_budget_uses_latest_database_tokens(conn, tmp_path):
    _make_task(conn)
    db_path = tmp_path / "promise.db"

    def raise_tokens(_args):
        other = connect(db_path)
        try:
            with transaction(other):
                other.execute(
                    "UPDATE tasks SET tokens_in = 10 WHERE task_id = ?", ("t1",)
                )
        finally:
            other.close()

    tool = RecordingTool(action=raise_tokens)
    model = FakeModel([_tool_reply("c1")])

    result = _engine(
        conn, tmp_path, model, {"read": tool}, max_tokens=5
    ).run_to_completion("t1")

    assert result.kind == "paused"
    assert result.reason == "budget"
    assert result.budget_kind == "tokens"
    assert _budget_event(conn)["kind"] == "tokens"


def test_resume_preserves_model_call_statistics(conn, tmp_path):
    _make_task(conn)
    first_model = FakeModel([_tool_reply("c1")])
    first = _engine(
        conn, tmp_path, first_model, {"read": RecordingTool()}, max_model_calls=1
    ).run_to_completion("t1")

    assert first.reason == "budget"
    assert get_task(conn, "t1")["model_calls"] == 1

    second_model = FakeModel([AIMessage(content="done")])
    second = _engine(
        conn, tmp_path, second_model, max_model_calls=1
    ).run_to_completion("t1")

    assert second.answer == "done"
    assert get_task(conn, "t1")["model_calls"] == 2
