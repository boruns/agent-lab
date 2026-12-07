from collections.abc import Sequence
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest

from agent_lab import (
    Agent,
    AgentCancelledError,
    AgentTimeoutError,
    CalculatorTool,
    CancellationToken,
    FinalAnswer,
    Message,
    ModelStreamError,
    ModelStreamErrorKind,
    StepLimitExceeded,
    ToolCall,
    ToolCallBatch,
    ToolErrorKind,
    ToolPermission,
    ToolPermissionDeniedError,
)
from agent_lab.contracts import Decision, TextDeltaHandler, ToolDefinition
from agent_lab.deepseek import (
    DeepSeekResponsesTransport,
    ProviderCallRecord,
    ProviderUsage,
)
from agent_lab.providers import (
    DeepSeekResponsesAdapter,
    UnsupportedProviderResponseError,
)
from agent_lab.testing import RecordingTool, ScriptedModel
from agent_lab.tracing import (
    DecisionKind,
    ModelTurnTrace,
    ModelUsage,
    RunEndReason,
    RunStatus,
    RunTrace,
    ToolCallRef,
    ToolResultTrace,
)


def test_calculator_result_and_trace_associate_the_same_call() -> None:
    calculator = CalculatorTool()
    proposal = ToolCall(calculator.name, {"expression": "2 * (3 + 4)"}, "call_calc")
    traces: list[RunTrace] = []
    with Agent(ScriptedModel([proposal, FinalAnswer("14")]), [calculator]) as agent:
        result = agent.run("2 * (3 + 4)", on_run_trace=traces.append)

    assert result.answer == "14"
    assert result.steps == 2
    assert [(item.role, item.call_id) for item in result.messages] == [
        ("user", None),
        ("assistant", "call_calc"),
        ("tool", "call_calc"),
        ("assistant", None),
    ]
    assert result.messages[2].content == "14"
    call = ToolCallRef(calculator.name, "call_calc")
    assert traces == [
        RunTrace(
            RunStatus.SUCCEEDED,
            RunEndReason.FINAL_ANSWER,
            (
                ModelTurnTrace(1, DecisionKind.TOOL_CALL, (call,)),
                ToolResultTrace(1, call),
                ModelTurnTrace(2, DecisionKind.FINAL_ANSWER),
            ),
        )
    ]


def test_parallel_batch_trace_follows_original_call_order() -> None:
    tool = RecordingTool("lookup", "found")
    calls = (ToolCall("lookup", {}, "call_b"), ToolCall("lookup", {}, "call_a"))
    model = ScriptedModel([ToolCallBatch(calls), FinalAnswer("done")])
    traces: list[RunTrace] = []

    with Agent(model, [tool], parallel_tool_calls=True) as agent:
        agent.run("look up both", on_run_trace=traces.append)

    first = ToolCallRef("lookup", "call_b")
    second = ToolCallRef("lookup", "call_a")
    assert len(traces) == 1
    assert traces[0].events == (
        ModelTurnTrace(1, DecisionKind.TOOL_CALL_BATCH, (first, second)),
        ToolResultTrace(1, first),
        ToolResultTrace(1, second),
        ModelTurnTrace(2, DecisionKind.FINAL_ANSWER),
    )


def test_invalid_arguments_produce_a_tool_result_with_a_stable_kind() -> None:
    calculator = CalculatorTool()
    proposal = ToolCall(calculator.name, {"expression": 14})
    traces: list[RunTrace] = []
    with Agent(
        ScriptedModel([proposal, FinalAnswer("invalid")]), [calculator]
    ) as agent:
        result = agent.run("calculate", on_run_trace=traces.append)

    assert result.answer == "invalid"
    assert len(traces) == 1
    assert traces[0].events[1] == ToolResultTrace(
        1, ToolCallRef(calculator.name, None), ToolErrorKind.INVALID_ARGUMENTS
    )


def test_permission_failure_keeps_proposal_without_a_tool_result() -> None:
    tool = RecordingTool("write_note", "saved", permission=ToolPermission.WRITE)
    model = ScriptedModel([ToolCall(tool.name, {"body": "private"}, "call_note")])
    traces: list[RunTrace] = []
    with Agent(model, [tool]) as agent, pytest.raises(ToolPermissionDeniedError):
        agent.run("write something", on_run_trace=traces.append)

    assert tool.calls == []
    assert traces == [
        RunTrace(
            RunStatus.FAILED,
            RunEndReason.ERROR,
            (
                ModelTurnTrace(
                    1, DecisionKind.TOOL_CALL, (ToolCallRef(tool.name, "call_note"),)
                ),
            ),
        )
    ]


def test_step_limit_preserves_the_last_tool_result() -> None:
    tool = RecordingTool("lookup", "found")
    model = ScriptedModel([ToolCall(tool.name, {})])
    traces: list[RunTrace] = []
    with Agent(model, [tool], max_steps=1) as agent, pytest.raises(StepLimitExceeded):
        agent.run("look up", on_run_trace=traces.append)

    call = ToolCallRef(tool.name, None)
    assert traces == [
        RunTrace(
            RunStatus.FAILED,
            RunEndReason.STEP_LIMIT,
            (
                ModelTurnTrace(1, DecisionKind.TOOL_CALL, (call,)),
                ToolResultTrace(1, call),
            ),
        )
    ]


@pytest.mark.parametrize("cancelled", [False, True])
def test_early_stop_does_not_claim_a_model_turn(cancelled: bool) -> None:
    model = ScriptedModel([])
    traces: list[RunTrace] = []
    token = CancellationToken()
    if cancelled:
        token.cancel()

    expected_error = AgentCancelledError if cancelled else AgentTimeoutError
    with Agent(model, clock=lambda: 0.0) as agent, pytest.raises(expected_error):
        agent.run("hi", timeout=0, cancellation_token=token, on_run_trace=traces.append)

    assert model.calls == []
    status = RunStatus.CANCELLED if cancelled else RunStatus.FAILED
    reason = RunEndReason.CANCELLED if cancelled else RunEndReason.TIMEOUT
    assert traces == [RunTrace(status, reason, ())]


class TerminatingStreamingModel(ScriptedModel):
    def __init__(self, error: ModelStreamError) -> None:
        super().__init__([])
        self.error = error

    def decide_stream(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolDefinition],
        *,
        on_text_delta: TextDeltaHandler,
        cancellation_token: CancellationToken | None = None,
    ) -> Decision:
        on_text_delta(self.error.partial_text)
        raise self.error


@pytest.mark.parametrize(
    ("kind", "exception_type", "status", "reason"),
    [
        (
            ModelStreamErrorKind.CANCELLED,
            AgentCancelledError,
            RunStatus.CANCELLED,
            RunEndReason.CANCELLED,
        ),
        (
            ModelStreamErrorKind.INTERRUPTED,
            ModelStreamError,
            RunStatus.FAILED,
            RunEndReason.MODEL_STREAM_ERROR,
        ),
    ],
)
def test_stream_termination_keeps_partial_text_outside_trace(
    kind: ModelStreamErrorKind,
    exception_type: type[Exception],
    status: RunStatus,
    reason: RunEndReason,
) -> None:
    error = ModelStreamError(
        "stream ended", kind=kind, partial_text="private partial", retryable=False
    )
    traces: list[RunTrace] = []
    deltas: list[str] = []

    with (
        Agent(TerminatingStreamingModel(error)) as agent,
        pytest.raises(exception_type) as raised,
    ):
        agent.run("hi", on_text_delta=deltas.append, on_run_trace=traces.append)

    assert deltas == ["private partial"]
    assert isinstance(raised.value, (AgentCancelledError, ModelStreamError))
    assert raised.value is error or raised.value.__cause__ is error
    assert raised.value.partial_text == "private partial"
    assert traces == [RunTrace(status, reason, (ModelTurnTrace(1, None),), kind)]


def _sdk_response(data: dict[str, Any]) -> Mock:
    response = Mock()
    response.model_dump.return_value = data
    return response


def _provider_response(text: str) -> dict[str, Any]:
    return {
        "id": "resp_trace",
        "model": "fixture-model",
        "status": "completed",
        "output": [
            {
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": text}],
            }
        ],
        "usage": {
            "input_tokens": 6,
            "output_tokens": 2,
            "total_tokens": 8,
            "input_tokens_details": {"cached_tokens": 3},
            "output_tokens_details": {"reasoning_tokens": 1},
        },
    }


@pytest.mark.parametrize("streaming", [False, True])
def test_transport_usage_reaches_the_turn_in_both_modes(streaming: bool) -> None:
    client = Mock()
    data = _provider_response("hi")
    deltas: list[str] = []
    stream = MagicMock()
    if streaming:
        stream.__next__.side_effect = [
            _sdk_response(
                {
                    "type": "response.output_text.delta",
                    "sequence_number": 0,
                    "delta": "hi",
                }
            ),
            _sdk_response(
                {"type": "response.completed", "sequence_number": 1, "response": data}
            ),
        ]
        client.responses.create.return_value = stream
    else:
        client.responses.create.return_value = _sdk_response(data)

    records: list[ProviderCallRecord] = []
    traces: list[RunTrace] = []
    transport = DeepSeekResponsesTransport(client, record_call=records.append)
    model = DeepSeekResponsesAdapter("fixture-model", transport)
    with Agent(model) as agent:
        result = agent.run(
            "hi",
            on_text_delta=deltas.append if streaming else None,
            on_run_trace=traces.append,
        )

    assert result.answer == "hi"
    assert records == [
        ProviderCallRecord("resp_trace", "fixture-model", ProviderUsage(6, 2, 8, 3, 1))
    ]
    observed = ModelUsage("resp_trace", "fixture-model", 6, 2, 8, 3, 1)
    assert traces == [
        RunTrace(
            RunStatus.SUCCEEDED,
            RunEndReason.FINAL_ANSWER,
            (ModelTurnTrace(1, DecisionKind.FINAL_ANSWER, usage=(observed,)),),
        )
    ]
    assert deltas == (["hi"] if streaming else [])
    if streaming:
        stream.close.assert_called_once()


def test_usage_survives_a_response_that_adapter_cannot_parse() -> None:
    client = Mock()
    data = _provider_response("hi")
    data["output"] = []
    client.responses.create.return_value = _sdk_response(data)
    model = DeepSeekResponsesAdapter(
        "fixture-model", DeepSeekResponsesTransport(client)
    )
    traces: list[RunTrace] = []

    with Agent(model) as agent, pytest.raises(UnsupportedProviderResponseError):
        agent.run("hi", on_run_trace=traces.append)

    observed = ModelUsage("resp_trace", "fixture-model", 6, 2, 8, 3, 1)
    assert traces == [
        RunTrace(
            RunStatus.FAILED,
            RunEndReason.ERROR,
            (ModelTurnTrace(1, None, usage=(observed,)),),
        )
    ]


def test_observer_error_does_not_replace_primary_failure() -> None:
    token = CancellationToken()
    token.cancel()
    observed: list[RunTrace] = []

    def fail_after_receiving(trace: RunTrace) -> None:
        observed.append(trace)
        raise OSError("trace sink unavailable")

    with Agent(ScriptedModel([])) as agent, pytest.raises(AgentCancelledError):
        agent.run("hi", cancellation_token=token, on_run_trace=fail_after_receiving)

    assert observed == [RunTrace(RunStatus.CANCELLED, RunEndReason.CANCELLED, ())]
