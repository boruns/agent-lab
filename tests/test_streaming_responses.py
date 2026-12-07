from __future__ import annotations

import unittest
from collections.abc import Mapping, Sequence
from typing import Any

import httpx2
import openai

from agent_lab import (
    Agent,
    AgentCancelledError,
    CancellationToken,
    FinalAnswer,
    Message,
    ModelStreamError,
    ModelStreamErrorKind,
    ToolCall,
)
from agent_lab.contracts import Decision, ToolDefinition
from agent_lab.deepseek import (
    DeepSeekResponsesTransport,
    ProviderCallRecord,
    ProviderErrorKind,
    ProviderTransportError,
    ProviderUsage,
)
from agent_lab.providers import DeepSeekResponsesAdapter


def completed_text_response(text: str) -> dict[str, Any]:
    return {
        "id": "resp_stream",
        "status": "completed",
        "model": "deepseek-flash",
        "output": [
            {
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": text}],
            }
        ],
        "usage": {
            "input_tokens": 4,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens": 2,
            "output_tokens_details": {"reasoning_tokens": 0},
            "total_tokens": 6,
        },
    }


def event(event_type: str, sequence_number: int, **values: Any) -> dict[str, Any]:
    return {
        "type": event_type,
        "sequence_number": sequence_number,
        **values,
    }


class FakeSDKEvent:
    def __init__(self, data: Mapping[str, Any]) -> None:
        self._data = dict(data)

    def model_dump(self, *, mode: str) -> dict[str, Any]:
        if mode != "json":
            raise AssertionError("stream events must be normalized as JSON")
        return dict(self._data)


class FakeSDKStream:
    def __init__(
        self,
        events: Sequence[Mapping[str, Any]],
        *,
        iteration_error: BaseException | None = None,
    ) -> None:
        self._events = iter(FakeSDKEvent(item) for item in events)
        self._iteration_error = iteration_error
        self._raised_error = False
        self.closed = False

    def __iter__(self) -> FakeSDKStream:
        return self

    def __next__(self) -> FakeSDKEvent:
        try:
            return next(self._events)
        except StopIteration:
            if self._iteration_error is not None and not self._raised_error:
                self._raised_error = True
                raise self._iteration_error
            raise

    def close(self) -> None:
        self.closed = True


class FakeStreamingResponsesResource:
    def __init__(self, stream: FakeSDKStream) -> None:
        self._stream = stream
        self.calls: list[dict[str, Any]] = []

    def create(self, **payload: Any) -> FakeSDKStream:
        self.calls.append(payload)
        return self._stream


class RaisingStreamingResponsesResource:
    def __init__(self, error: BaseException) -> None:
        self._error = error

    def create(self, **payload: Any) -> FakeSDKStream:
        raise self._error


class FakeStreamingClient:
    def __init__(self, responses: Any) -> None:
        self.responses = responses


class DeepSeekStreamingTransportTests(unittest.TestCase):
    def test_creation_timeout_is_mapped_before_iteration(self) -> None:
        request = httpx2.Request("POST", "https://api.deepseek.com/responses")
        transport = DeepSeekResponsesTransport(
            FakeStreamingClient(
                RaisingStreamingResponsesResource(openai.APITimeoutError(request))
            )
        )

        with self.assertRaises(ProviderTransportError) as raised:
            list(transport.stream_response({"model": "deepseek-flash", "stream": True}))

        self.assertEqual(ProviderErrorKind.TIMEOUT, raised.exception.kind)
        self.assertTrue(raised.exception.retryable)

    def test_stream_events_are_normalized_recorded_and_closed(self) -> None:
        response = completed_text_response("hello")
        sdk_stream = FakeSDKStream(
            [
                event("response.output_text.delta", 0, delta="hello"),
                event("response.completed", 1, response=response),
            ]
        )
        resource = FakeStreamingResponsesResource(sdk_stream)
        records: list[ProviderCallRecord] = []
        transport = DeepSeekResponsesTransport(
            FakeStreamingClient(resource),
            record_call=records.append,
        )
        payload = {"model": "deepseek-flash", "input": "hi", "stream": True}

        received = list(transport.stream_response(payload))

        self.assertEqual("response.output_text.delta", received[0]["type"])
        self.assertEqual([payload], resource.calls)
        self.assertTrue(sdk_stream.closed)
        self.assertEqual(
            [
                ProviderCallRecord(
                    response_id="resp_stream",
                    model="deepseek-flash",
                    usage=ProviderUsage(4, 2, 6),
                )
            ],
            records,
        )

    def test_iteration_connection_error_is_mapped_and_stream_is_closed(self) -> None:
        request = httpx2.Request("POST", "https://api.deepseek.com/responses")
        sdk_stream = FakeSDKStream(
            [event("response.output_text.delta", 0, delta="partial")],
            iteration_error=openai.APIConnectionError(request=request),
        )
        transport = DeepSeekResponsesTransport(
            FakeStreamingClient(FakeStreamingResponsesResource(sdk_stream))
        )

        with self.assertRaises(ProviderTransportError) as raised:
            list(transport.stream_response({"model": "deepseek-flash", "stream": True}))

        self.assertEqual(ProviderErrorKind.CONNECTION, raised.exception.kind)
        self.assertTrue(raised.exception.retryable)
        self.assertTrue(sdk_stream.closed)


class ClosableEventStream:
    def __init__(self, events: Sequence[Mapping[str, Any]]) -> None:
        self._events = iter(dict(item) for item in events)
        self.closed = False

    def __iter__(self) -> ClosableEventStream:
        return self

    def __next__(self) -> Mapping[str, Any]:
        return next(self._events)

    def close(self) -> None:
        self.closed = True


class RecordingStreamingTransport:
    def __init__(self, events: Sequence[Mapping[str, Any]]) -> None:
        self.stream = ClosableEventStream(events)
        self.requests: list[dict[str, Any]] = []

    def create_response(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        raise AssertionError(f"unexpected non-streaming request: {payload!r}")

    def stream_response(self, payload: Mapping[str, Any]) -> ClosableEventStream:
        self.requests.append(dict(payload))
        return self.stream


class DeepSeekStreamingAdapterTests(unittest.TestCase):
    def test_text_deltas_are_published_and_terminal_response_is_authoritative(
        self,
    ) -> None:
        transport = RecordingStreamingTransport(
            [
                event("response.output_text.delta", 0, delta="hel"),
                event("response.output_text.delta", 1, delta="lo"),
                event(
                    "response.completed",
                    2,
                    response=completed_text_response("hello"),
                ),
            ]
        )
        adapter = DeepSeekResponsesAdapter("deepseek-flash", transport)
        deltas: list[str] = []

        decision = adapter.decide_stream(
            [Message(role="user", content="hi")],
            [],
            on_text_delta=deltas.append,
        )

        self.assertEqual(FinalAnswer("hello"), decision)
        self.assertEqual(["hel", "lo"], deltas)
        self.assertTrue(transport.requests[0]["stream"])
        self.assertTrue(transport.stream.closed)

    def test_completed_text_must_match_published_deltas(self) -> None:
        transport = RecordingStreamingTransport(
            [
                event("response.output_text.delta", 0, delta="partial"),
                event(
                    "response.completed",
                    1,
                    response=completed_text_response("different"),
                ),
            ]
        )
        adapter = DeepSeekResponsesAdapter("deepseek-flash", transport)

        with self.assertRaises(ModelStreamError) as raised:
            adapter.decide_stream(
                [Message(role="user", content="hi")],
                [],
                on_text_delta=lambda _delta: None,
            )

        self.assertEqual(ModelStreamErrorKind.PROTOCOL, raised.exception.kind)
        self.assertEqual("partial", raised.exception.partial_text)
        self.assertFalse(raised.exception.retryable)

    def test_incomplete_terminal_event_preserves_partial_text(self) -> None:
        transport = RecordingStreamingTransport(
            [
                event("response.output_text.delta", 0, delta="partial"),
                event(
                    "response.incomplete",
                    1,
                    response={
                        "status": "incomplete",
                        "incomplete_details": {"reason": "max_output_tokens"},
                        "output": [],
                    },
                ),
            ]
        )
        adapter = DeepSeekResponsesAdapter("deepseek-flash", transport)

        with self.assertRaises(ModelStreamError) as raised:
            adapter.decide_stream(
                [Message(role="user", content="hi")],
                [],
                on_text_delta=lambda _delta: None,
            )

        self.assertEqual(ModelStreamErrorKind.INCOMPLETE, raised.exception.kind)
        self.assertEqual("partial", raised.exception.partial_text)
        self.assertFalse(raised.exception.retryable)
        self.assertTrue(transport.stream.closed)

    def test_eof_without_terminal_event_is_an_interruption(self) -> None:
        transport = RecordingStreamingTransport(
            [event("response.output_text.delta", 0, delta="partial")]
        )
        adapter = DeepSeekResponsesAdapter("deepseek-flash", transport)

        with self.assertRaises(ModelStreamError) as raised:
            adapter.decide_stream(
                [Message(role="user", content="hi")],
                [],
                on_text_delta=lambda _delta: None,
            )

        self.assertEqual(ModelStreamErrorKind.INTERRUPTED, raised.exception.kind)
        self.assertEqual("partial", raised.exception.partial_text)
        self.assertTrue(raised.exception.retryable)

    def test_failed_terminal_event_preserves_partial_text(self) -> None:
        transport = RecordingStreamingTransport(
            [
                event("response.output_text.delta", 0, delta="partial"),
                event(
                    "response.failed",
                    1,
                    response={
                        "status": "failed",
                        "error": {
                            "code": "server_error",
                            "message": "generation failed",
                        },
                        "output": [],
                    },
                ),
            ]
        )
        adapter = DeepSeekResponsesAdapter("deepseek-flash", transport)

        with self.assertRaises(ModelStreamError) as raised:
            adapter.decide_stream(
                [Message(role="user", content="hi")],
                [],
                on_text_delta=lambda _delta: None,
            )

        self.assertEqual(ModelStreamErrorKind.FAILED, raised.exception.kind)
        self.assertEqual("partial", raised.exception.partial_text)
        self.assertFalse(raised.exception.retryable)

    def test_sequence_numbers_must_be_strictly_contiguous(self) -> None:
        transport = RecordingStreamingTransport(
            [
                event("response.output_text.delta", 0, delta="hel"),
                event("response.output_text.delta", 2, delta="lo"),
            ]
        )
        adapter = DeepSeekResponsesAdapter("deepseek-flash", transport)

        with self.assertRaises(ModelStreamError) as raised:
            adapter.decide_stream(
                [Message(role="user", content="hi")],
                [],
                on_text_delta=lambda _delta: None,
            )

        self.assertEqual(ModelStreamErrorKind.PROTOCOL, raised.exception.kind)
        self.assertEqual("hel", raised.exception.partial_text)
        self.assertFalse(raised.exception.retryable)

    def test_cancellation_stops_before_later_events_and_closes_stream(self) -> None:
        token = CancellationToken()
        transport = RecordingStreamingTransport(
            [
                event("response.output_text.delta", 0, delta="partial"),
                event("response.output_text.delta", 1, delta=" ignored"),
            ]
        )
        adapter = DeepSeekResponsesAdapter("deepseek-flash", transport)

        def cancel_after_first_delta(_delta: str) -> None:
            token.cancel()

        with self.assertRaises(ModelStreamError) as raised:
            adapter.decide_stream(
                [Message(role="user", content="hi")],
                [],
                on_text_delta=cancel_after_first_delta,
                cancellation_token=token,
            )

        self.assertEqual(ModelStreamErrorKind.CANCELLED, raised.exception.kind)
        self.assertEqual("partial", raised.exception.partial_text)
        self.assertTrue(transport.stream.closed)

    def test_function_arguments_are_not_executed_or_published_before_terminal(
        self,
    ) -> None:
        response = {
            "id": "resp_call",
            "status": "completed",
            "model": "deepseek-flash",
            "output": [
                {
                    "type": "function_call",
                    "status": "completed",
                    "call_id": "call_weather",
                    "name": "weather",
                    "arguments": '{"city":"Shanghai"}',
                }
            ],
            "usage": {
                "input_tokens": 4,
                "output_tokens": 4,
                "total_tokens": 8,
            },
        }
        transport = RecordingStreamingTransport(
            [
                event(
                    "response.function_call_arguments.delta",
                    0,
                    delta='{"city":',
                ),
                event("response.completed", 1, response=response),
            ]
        )
        adapter = DeepSeekResponsesAdapter("deepseek-flash", transport)
        deltas: list[str] = []

        decision = adapter.decide_stream(
            [Message(role="user", content="weather")],
            [],
            on_text_delta=deltas.append,
        )

        self.assertEqual(
            ToolCall(
                "weather",
                {"city": "Shanghai"},
                call_id="call_weather",
            ),
            decision,
        )
        self.assertEqual([], deltas)


class RecordingStreamingModel:
    def decide(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolDefinition],
    ) -> Decision:
        raise AssertionError("Agent should select decide_stream")

    def decide_stream(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolDefinition],
        *,
        on_text_delta: Any,
        cancellation_token: CancellationToken | None = None,
    ) -> Decision:
        on_text_delta("hel")
        on_text_delta("lo")
        return FinalAnswer("hello")


class CancelledStreamingModel(RecordingStreamingModel):
    def decide_stream(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolDefinition],
        *,
        on_text_delta: Any,
        cancellation_token: CancellationToken | None = None,
    ) -> Decision:
        on_text_delta("partial")
        raise ModelStreamError(
            "stream cancelled",
            kind=ModelStreamErrorKind.CANCELLED,
            partial_text="partial",
            retryable=False,
        )


class AgentStreamingTests(unittest.TestCase):
    def test_agent_dispatches_streaming_model_and_keeps_final_history(self) -> None:
        deltas: list[str] = []

        result = Agent(RecordingStreamingModel()).run(
            "hi",
            on_text_delta=deltas.append,
        )

        self.assertEqual("hello", result.answer)
        self.assertEqual(["hel", "lo"], deltas)
        self.assertEqual("hello", result.messages[-1].content)

    def test_agent_maps_model_cancellation_and_preserves_partial_text(self) -> None:
        with self.assertRaises(AgentCancelledError) as raised:
            Agent(CancelledStreamingModel()).run(
                "hi",
                on_text_delta=lambda _delta: None,
            )

        self.assertEqual("partial", raised.exception.partial_text)


if __name__ == "__main__":
    unittest.main()
