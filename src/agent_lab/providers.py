"""Provider request/response mapping with an injected transport boundary."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from contextlib import closing
from itertools import count, pairwise
from typing import Any, Protocol, runtime_checkable

from .contracts import (
    CancellationToken,
    Decision,
    FinalAnswer,
    Message,
    ModelStreamError,
    ModelStreamErrorKind,
    TextDeltaHandler,
    ToolCall,
    ToolCallBatch,
    ToolDefinition,
)
from .deepseek import ProviderErrorKind, ProviderTransportError

_PUBLIC_TOOL_NAME_PATTERN = re.compile(
    r"[A-Za-z][A-Za-z0-9_-]*(?:\.[A-Za-z][A-Za-z0-9_-]*)?\Z"
)
_PROVIDER_TOOL_NAME_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_STREAM_LIFECYCLE_EVENTS = frozenset(
    {
        "response.created",
        "response.in_progress",
        "response.output_item.added",
        "response.output_item.done",
        "response.content_part.added",
        "response.content_part.done",
        "response.output_text.done",
        "response.function_call_arguments.delta",
        "response.function_call_arguments.done",
    }
)
_STREAM_TERMINAL_EVENTS = frozenset(
    {"response.completed", "response.incomplete", "response.failed"}
)


class ProviderMappingError(ValueError):
    """Raised when a project value cannot be represented by a provider."""


class UnsupportedProviderResponseError(RuntimeError):
    """Raised when a response needs a capability from a later lesson."""


class ProviderTransport(Protocol):
    """Minimal synchronous JSON transport injected into an adapter."""

    def create_response(
        self,
        payload: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """Send one provider request and return the decoded JSON object."""
        ...


class ProviderEventStream(Protocol):
    """Closable stream of provider-neutral event mappings."""

    def __iter__(self) -> ProviderEventStream: ...

    def __next__(self) -> Mapping[str, Any]: ...

    def close(self) -> None:
        """Release the underlying HTTP response."""
        ...


@runtime_checkable
class StreamingProviderTransport(ProviderTransport, Protocol):
    """Optional transport capability for semantic streaming events."""

    def stream_response(
        self,
        payload: Mapping[str, Any],
    ) -> ProviderEventStream:
        """Yield decoded event mappings and close the SDK stream on exit."""
        ...


def _stream_transport_error(
    error: ProviderTransportError,
    partial_text: str,
) -> ModelStreamError:
    if error.kind is ProviderErrorKind.PROTOCOL:
        kind = ModelStreamErrorKind.PROTOCOL
    elif error.retryable:
        kind = ModelStreamErrorKind.INTERRUPTED
    else:
        kind = ModelStreamErrorKind.FAILED
    return ModelStreamError(
        str(error), kind=kind, partial_text=partial_text, retryable=error.retryable
    )


class ProviderToolNameCodec:
    """Reversibly map registry public names to provider-safe names."""

    @classmethod
    def encode(cls, public_name: str) -> str:
        if _PUBLIC_TOOL_NAME_PATTERN.fullmatch(public_name) is None:
            raise ProviderMappingError(
                f"Invalid registry public tool name: {public_name!r}"
            )

        provider_name = public_name.replace("_", "_u").replace(".", "_d")
        if len(provider_name) > 128:
            raise ProviderMappingError(
                "Encoded provider tool name exceeds the 128 character limit"
            )
        if _PROVIDER_TOOL_NAME_PATTERN.fullmatch(provider_name) is None:
            raise ProviderMappingError(
                f"Invalid encoded provider tool name: {provider_name!r}"
            )
        return provider_name

    @classmethod
    def decode(cls, provider_name: str) -> str:
        if len(provider_name) > 128:
            raise ProviderMappingError(
                "Provider tool name exceeds the 128 character limit"
            )
        if _PROVIDER_TOOL_NAME_PATTERN.fullmatch(provider_name) is None:
            raise ProviderMappingError(f"Invalid provider tool name: {provider_name!r}")

        decoded: list[str] = []
        index = 0
        while index < len(provider_name):
            character = provider_name[index]
            if character != "_":
                decoded.append(character)
                index += 1
                continue

            if index + 1 >= len(provider_name):
                raise ProviderMappingError("Incomplete provider tool name escape")

            escape = provider_name[index + 1]
            if escape == "u":
                decoded.append("_")
            elif escape == "d":
                decoded.append(".")
            else:
                raise ProviderMappingError(
                    f"Unknown provider tool name escape: _{escape}"
                )
            index += 2

        public_name = "".join(decoded)
        if _PUBLIC_TOOL_NAME_PATTERN.fullmatch(public_name) is None:
            raise ProviderMappingError(
                f"Decoded registry public tool name is invalid: {public_name!r}"
            )
        return public_name


class DeepSeekResponsesAdapter:
    """Map project contracts to the DeepSeek Responses API JSON shape."""

    def __init__(self, model: str, transport: ProviderTransport) -> None:
        if not model:
            raise ValueError("model must not be empty")
        self._model = model
        self._transport = transport

    def decide(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolDefinition],
    ) -> Decision:
        payload = self.build_request(messages, tools)
        response = self._transport.create_response(payload)
        return self.parse_response(response)

    def decide_stream(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolDefinition],
        *,
        on_text_delta: TextDeltaHandler,
        cancellation_token: CancellationToken | None = None,
    ) -> Decision:
        """Consume one semantic event stream and return its terminal decision."""
        transport = self._transport
        if not isinstance(transport, StreamingProviderTransport):
            raise TypeError("decide_stream requires a StreamingProviderTransport")

        fragments: list[str] = []

        def check_cancelled() -> None:
            if cancellation_token is not None and cancellation_token.is_cancelled:
                raise ModelStreamError(
                    "Model stream was cancelled",
                    kind=ModelStreamErrorKind.CANCELLED,
                    partial_text="".join(fragments),
                    retryable=False,
                )

        check_cancelled()
        payload = {**self.build_request(messages, tools), "stream": True}
        check_cancelled()
        try:
            events = transport.stream_response(payload)
        except ProviderTransportError as error:
            raise _stream_transport_error(error, "") from error

        with closing(events):
            for expected_sequence in count():
                # The next read can block, so check both sides of the read.
                # This also checks cancellation after a text callback returns.
                check_cancelled()
                try:
                    event = next(events)
                except StopIteration:
                    break
                except ProviderTransportError as error:
                    check_cancelled()
                    raise _stream_transport_error(error, "".join(fragments)) from error
                check_cancelled()

                try:
                    event_type = self._validate_stream_event(event, expected_sequence)
                    if event_type in _STREAM_TERMINAL_EVENTS:
                        return self._finish_stream(
                            event_type, event, "".join(fragments)
                        )
                except UnsupportedProviderResponseError as error:
                    raise ModelStreamError(
                        str(error),
                        kind=ModelStreamErrorKind.PROTOCOL,
                        partial_text="".join(fragments),
                        retryable=False,
                    ) from error

                if event_type == "response.output_text.delta":
                    delta = event["delta"]
                    if delta:
                        fragments.append(delta)
                        on_text_delta(delta)

            check_cancelled()
            raise ModelStreamError(
                "Model stream ended before a terminal event",
                kind=ModelStreamErrorKind.INTERRUPTED,
                partial_text="".join(fragments),
                retryable=True,
            )

    @staticmethod
    def _validate_stream_event(event: Mapping[str, Any], expected_sequence: int) -> str:
        if not isinstance(event, Mapping):
            raise UnsupportedProviderResponseError("Stream event must be a mapping")

        sequence = event.get("sequence_number")
        if (
            isinstance(sequence, bool)
            or not isinstance(sequence, int)
            or sequence != expected_sequence
        ):
            raise UnsupportedProviderResponseError(
                f"Expected stream sequence_number {expected_sequence}, received {sequence!r}"
            )

        event_type = event.get("type")
        if not isinstance(event_type, str) or not event_type:
            raise UnsupportedProviderResponseError(
                f"Stream event {sequence} must have a non-empty type"
            )
        if event_type == "response.output_text.delta":
            if not isinstance(event.get("delta"), str):
                raise UnsupportedProviderResponseError(
                    f"Text delta at stream event {sequence} must be a string"
                )
        elif (
            event_type not in _STREAM_LIFECYCLE_EVENTS
            and event_type not in _STREAM_TERMINAL_EVENTS
        ):
            raise UnsupportedProviderResponseError(
                f"Unsupported stream event type {event_type!r} at sequence {sequence}"
            )
        return event_type

    def _finish_stream(
        self, event_type: str, event: Mapping[str, Any], partial_text: str
    ) -> Decision:
        response = event.get("response")
        if not isinstance(response, Mapping):
            raise UnsupportedProviderResponseError(
                f"{event_type} must contain a response mapping"
            )
        status = event_type.removeprefix("response.")
        if response.get("status") != status:
            raise UnsupportedProviderResponseError(
                f"{event_type} must contain a response with status {status!r}"
            )

        if status == "completed":
            decision = self.parse_response(response)
            if isinstance(decision, FinalAnswer) and decision.content != partial_text:
                raise UnsupportedProviderResponseError(
                    "Completed response text does not match the published deltas"
                )
            return decision

        if status == "incomplete":
            kind = ModelStreamErrorKind.INCOMPLETE
            details = response.get("incomplete_details")
            detail_field = "reason"
        else:
            kind = ModelStreamErrorKind.FAILED
            details = response.get("error")
            detail_field = "code"
        detail = details.get(detail_field) if isinstance(details, Mapping) else None
        message = f"Model stream ended with {event_type}"
        if isinstance(detail, str) and detail:
            message += f" ({detail_field}={detail!r})"
        raise ModelStreamError(
            message, kind=kind, partial_text=partial_text, retryable=False
        )

    def build_request(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolDefinition],
    ) -> dict[str, Any]:
        """Build one non-streaming, non-thinking Responses API request."""
        if self._contains_function_call_batch(messages):
            input_items = self._build_batched_function_call_history(messages)
            return self._build_request_from_input_items(input_items, tools)

        input_items: list[dict[str, Any]] = []
        pending_call: tuple[str, str] | None = None
        seen_call_ids: set[str] = set()

        for message in messages:
            # 证明发生了调用
            if pending_call is not None:
                pending_call_id, pending_name = pending_call
                if message.role != "tool":
                    raise ProviderMappingError(
                        f"Function call ID {pending_call_id!r} must be immediately "
                        "followed by its tool result"
                    )
                if message.call_id != pending_call_id:
                    raise ProviderMappingError(
                        f"Tool result call ID {message.call_id!r} does not match "
                        f"pending call ID {pending_call_id!r}"
                    )
                if message.name != pending_name:
                    raise ProviderMappingError(
                        f"Tool result for call ID {pending_call_id!r} does not match "
                        f"the pending tool name {pending_name!r}"
                    )

                input_items.append(self._build_function_call_output(message))
                pending_call = None
                continue

            if message.role == "tool":
                raise ProviderMappingError(
                    f"Tool result call ID {message.call_id!r} has no pending "
                    "function call"
                )

            # assistant 开始发起 function call
            if message.role == "assistant" and (
                message.call_id is not None
                or message.name is not None
                or message.arguments is not None
            ):
                # 构建 function call 结构体
                input_items.append(self._build_function_call(message))
                assert isinstance(message.call_id, str)
                assert isinstance(message.name, str)
                if message.call_id in seen_call_ids:
                    raise ProviderMappingError(
                        f"Duplicate function call ID {message.call_id!r}"
                    )
                seen_call_ids.add(message.call_id)
                pending_call = (message.call_id, message.name)
                continue
            if message.role not in ("user", "assistant"):
                raise ProviderMappingError(
                    f"Unsupported project message role: {message.role!r}"
                )
            input_items.append(
                {
                    "type": "message",
                    "role": message.role,
                    "content": message.content,
                }
            )

        # 走到这一步代表有没有调用的 function call,因为上一步有的话就会将 pending call 置空
        if pending_call is not None:
            pending_call_id, _ = pending_call
            raise ProviderMappingError(
                f"Function call ID {pending_call_id!r} has no matching tool result"
            )

        return self._build_request_from_input_items(input_items, tools)

    def _build_request_from_input_items(
        self,
        input_items: list[dict[str, Any]],
        tools: Sequence[ToolDefinition],
    ) -> dict[str, Any]:
        request: dict[str, Any] = {
            "model": self._model,
            "input": input_items,
            "reasoning": {"effort": "none"},
            "stream": False,
        }
        if tools:
            request["tools"] = [
                {
                    "type": "function",
                    "name": ProviderToolNameCodec.encode(tool.name),
                    "description": tool.description,
                    "parameters": dict(tool.parameters),
                }
                for tool in tools
            ]
        return request

    @staticmethod
    def _is_function_call_message(message: Message) -> bool:
        return message.role == "assistant" and (
            message.call_id is not None
            or message.name is not None
            or message.arguments is not None
        )

    @classmethod
    def _contains_function_call_batch(cls, messages: Sequence[Message]) -> bool:
        return any(
            cls._is_function_call_message(first)
            and cls._is_function_call_message(second)
            for first, second in pairwise(messages)
        )

    def _build_batched_function_call_history(
        self,
        messages: Sequence[Message],
    ) -> list[dict[str, Any]]:
        """Serialize call blocks followed by their ordered result blocks."""
        items: list[dict[str, Any]] = []
        seen_call_ids: set[str] = set()
        message_index = 0

        while message_index < len(messages):
            message = messages[message_index]

            if self._is_function_call_message(message):
                call_block: list[Message] = []
                while message_index < len(messages):
                    call_message = messages[message_index]
                    if not self._is_function_call_message(call_message):
                        break

                    function_call = self._build_function_call(call_message)
                    assert isinstance(call_message.call_id, str)
                    if call_message.call_id in seen_call_ids:
                        raise ProviderMappingError(
                            f"Duplicate function call ID {call_message.call_id!r}"
                        )

                    seen_call_ids.add(call_message.call_id)
                    call_block.append(call_message)
                    items.append(function_call)
                    message_index += 1

                for call_message in call_block:
                    assert isinstance(call_message.call_id, str)
                    assert isinstance(call_message.name, str)
                    if message_index >= len(messages):
                        raise ProviderMappingError(
                            f"Function call ID {call_message.call_id!r} has no "
                            "matching tool result"
                        )

                    result_message = messages[message_index]
                    if result_message.role != "tool":
                        raise ProviderMappingError(
                            f"Function call ID {call_message.call_id!r} must be "
                            "followed by its ordered tool result"
                        )
                    if result_message.call_id != call_message.call_id:
                        raise ProviderMappingError(
                            f"Tool result call ID {result_message.call_id!r} does "
                            f"not match pending call ID {call_message.call_id!r}"
                        )
                    if result_message.name != call_message.name:
                        raise ProviderMappingError(
                            f"Tool result for call ID {call_message.call_id!r} does "
                            f"not match the pending tool name {call_message.name!r}"
                        )

                    items.append(self._build_function_call_output(result_message))
                    message_index += 1
                continue

            if message.role == "tool":
                raise ProviderMappingError(
                    f"Tool result call ID {message.call_id!r} has no pending "
                    "function call"
                )
            if message.role not in ("user", "assistant"):
                raise ProviderMappingError(
                    f"Unsupported project message role: {message.role!r}"
                )

            items.append(
                {
                    "type": "message",
                    "role": message.role,
                    "content": message.content,
                }
            )
            message_index += 1

        return items

    def _build_function_call(self, message: Message) -> dict[str, Any]:
        if message.role != "assistant":
            raise ProviderMappingError("Function call message role must be assistant")
        if not isinstance(message.call_id, str) or not message.call_id.strip():
            raise ProviderMappingError(
                "Function call message call ID must not be empty"
            )
        if not isinstance(message.name, str) or not message.name.strip():
            raise ProviderMappingError("Function call message name must not be empty")
        if not isinstance(message.arguments, Mapping):
            raise ProviderMappingError(
                "Function call message arguments must be a mapping"
            )
        if message.content != "":
            raise ProviderMappingError("Function call message content must be empty")

        try:
            arguments = json.dumps(
                dict(message.arguments),
                ensure_ascii=False,
                separators=(",", ":"),
                allow_nan=False,
            )
        except (TypeError, ValueError) as error:
            raise ProviderMappingError(
                "Function call message arguments must be JSON serializable"
            ) from error

        return {
            "type": "function_call",
            "call_id": message.call_id,
            "name": ProviderToolNameCodec.encode(message.name),
            "arguments": arguments,
        }

    def _build_function_call_output(self, message: Message) -> dict[str, Any]:
        if message.role != "tool":
            raise ProviderMappingError("Function call output role must be tool")
        if not isinstance(message.call_id, str) or not message.call_id.strip():
            raise ProviderMappingError("Function call output call ID must not be empty")
        if not isinstance(message.name, str) or not message.name.strip():
            raise ProviderMappingError("Function call output name must not be empty")
        if message.arguments is not None:
            raise ProviderMappingError("Function call output arguments must be empty")
        if not isinstance(message.content, str):
            raise ProviderMappingError("Function call output must be text")

        # 这一步主要做校验
        # The Provider output item does not carry the name, but validating it here
        # prevents an invalid local Registry name from entering replay history.
        ProviderToolNameCodec.encode(message.name)

        return {
            "type": "function_call_output",
            "call_id": message.call_id,
            "output": message.content,
        }

    def parse_response(self, response: Mapping[str, Any]) -> Decision:
        """Parse the lesson-10 subset: one completed text response."""
        status = response.get("status")
        if status != "completed":
            raise UnsupportedProviderResponseError(
                f"Response status is {status!r}, not a completed answer"
            )

        output = response.get("output")
        if not isinstance(output, list):
            raise UnsupportedProviderResponseError("Response output must be a list")

        if len(output) > 1:
            # 当前只支持所有 items status 为 completed ，且 type 为 function call
            if all(
                isinstance(item, Mapping) and item.get("type") == "function_call"
                for item in output
            ):
                return self._parse_function_call_batch(output)
            raise UnsupportedProviderResponseError(
                "Response output contains mixed or unsupported item types"
            )
        if not output:
            raise UnsupportedProviderResponseError(
                "Response output must contain at least one item"
            )

        message = output[0]
        # 如果只有一个回答，就是 function call  就直接调用 tool
        if isinstance(message, Mapping) and message.get("type") == "function_call":
            return self._parse_function_call(message)
        if not isinstance(message, Mapping) or message.get("type") != "message":
            raise UnsupportedProviderResponseError(
                "Response output item must be a message"
            )
        if message.get("role") != "assistant":
            raise UnsupportedProviderResponseError(
                "Response message role must be assistant"
            )
        if message.get("status") != "completed":
            raise UnsupportedProviderResponseError(
                "Response message status must be completed"
            )

        content = message.get("content")
        if not isinstance(content, list):
            raise UnsupportedProviderResponseError(
                "Response message content must be a list"
            )

        output_texts: list[str] = []
        for content_part in content:
            if (
                not isinstance(content_part, Mapping)
                or content_part.get("type") != "output_text"
            ):
                raise UnsupportedProviderResponseError(
                    "Response message contains an unsupported content part"
                )
            text = content_part.get("text")
            if not isinstance(text, str):
                raise UnsupportedProviderResponseError(
                    "Response output_text must contain text"
                )
            if text:
                output_texts.append(text)

        if not output_texts:
            raise UnsupportedProviderResponseError(
                "Response message contains no output text"
            )
        return FinalAnswer("".join(output_texts))

    def _parse_function_call(self, item: Mapping[str, Any]) -> ToolCall:
        status = item.get("status")
        if status != "completed":
            raise UnsupportedProviderResponseError(
                f"Response status is {status!r}, not a completed function call"
            )
        call_id = item.get("call_id")
        provider_name = item.get("name")
        if not isinstance(call_id, str) or not call_id.strip():
            raise UnsupportedProviderResponseError(
                "Function call call_id must be a non-empty string"
            )
        if not isinstance(provider_name, str) or not provider_name.strip():
            raise UnsupportedProviderResponseError(
                "Function call name must be a non-empty string"
            )
        try:
            public_name = ProviderToolNameCodec.decode(provider_name)
        except ProviderMappingError as error:
            raise UnsupportedProviderResponseError(
                "Function call contains an invalid Provider tool name"
            ) from error

        arguments = item.get("arguments")
        if not isinstance(arguments, str) or not arguments.strip():
            raise UnsupportedProviderResponseError(
                "Function call arguments must be a non-empty JSON string"
            )
        try:
            parsed_arguments = json.loads(arguments)
        except json.JSONDecodeError as error:
            raise UnsupportedProviderResponseError(
                "Function call arguments must contain valid JSON"
            ) from error
        if not isinstance(parsed_arguments, dict):
            raise UnsupportedProviderResponseError(
                "Function call arguments must decode to a JSON object"
            )

        return ToolCall(
            name=public_name,
            arguments=parsed_arguments,
            call_id=call_id,
        )

    def _parse_function_call_batch(
        self,
        items: Sequence[Mapping[str, Any]],
    ) -> ToolCallBatch:
        """Parse one model turn containing multiple function calls."""
        seen_call_ids: set[str] = set()
        calls: list[ToolCall] = []
        for item in items:
            call = self._parse_function_call(item)
            assert isinstance(call.call_id, str)
            call_id = call.call_id
            if call_id in seen_call_ids:
                raise UnsupportedProviderResponseError(
                    f"Duplicate function call ID {call_id!r}"
                )
            seen_call_ids.add(call_id)
            calls.append(call)

        return ToolCallBatch(calls=tuple(calls))
