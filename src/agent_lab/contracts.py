"""Small, provider-neutral contracts used by the agent loop."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from threading import Event
from typing import Any, Literal, Protocol, Self, runtime_checkable

type Role = Literal["user", "assistant", "tool"]
type TextDeltaHandler = Callable[[str], None]


class ToolErrorKind(StrEnum):
    """Stable categories for expected tool-call failures."""

    INVALID_ARGUMENTS = "invalid_arguments"
    EXECUTION_ERROR = "execution_error"


class ToolPermission(StrEnum):
    """The highest class of effect a tool may perform."""

    READ = "read"
    WRITE = "write"


@dataclass(frozen=True)
class ToolExecutionContext:
    """Host-owned metadata for one physical tool attempt."""

    attempt: int = 1
    idempotency_key: str | None = None

    def __post_init__(self) -> None:
        if self.attempt < 1:
            raise ValueError("attempt must be at least 1")


@dataclass(frozen=True)
class ToolConfirmationRequest:
    """A valid write call awaiting a host-controlled decision."""

    tool_name: str
    arguments: Mapping[str, Any]
    idempotency_key: str


@dataclass(frozen=True)
class ToolError:
    kind: ToolErrorKind
    message: str
    retryable: bool = False


@dataclass(frozen=True)
class ToolResult:
    """Exactly one of ``output`` or ``error`` from a tool execution."""

    output: str | None = None
    error: ToolError | None = None

    def __post_init__(self) -> None:
        if (self.output is None) == (self.error is None):
            raise ValueError("ToolResult must contain exactly one of output or error")

    @classmethod
    def success(cls, output: str) -> Self:
        return cls(output=output)

    @classmethod
    def failure(
        cls,
        kind: ToolErrorKind,
        message: str,
        *,
        retryable: bool = False,
    ) -> Self:
        return cls(error=ToolError(kind=kind, message=message, retryable=retryable))

    @property
    def is_success(self) -> bool:
        return self.error is None


@dataclass(frozen=True)
class RetryPolicy:
    """Bounded exponential backoff for one tool call."""

    max_attempts: int = 3
    initial_delay: float = 0.1
    backoff_multiplier: float = 2.0
    max_delay: float = 5.0

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if self.initial_delay < 0:
            raise ValueError("initial_delay must not be negative")
        if self.backoff_multiplier < 1:
            raise ValueError("backoff_multiplier must be at least 1")
        if self.max_delay < 0:
            raise ValueError("max_delay must not be negative")

    def delay_after(self, failed_attempt: int) -> float:
        if failed_attempt < 1:
            raise ValueError("failed_attempt must be at least 1")
        delay = self.initial_delay * self.backoff_multiplier ** (failed_attempt - 1)
        return min(delay, self.max_delay)


class CancellationToken:
    """Thread-safe cooperative cancellation signal."""

    def __init__(self) -> None:
        self._event = Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def is_cancelled(self) -> bool:
        return self._event.is_set()


@dataclass(frozen=True)
class Message:
    role: Role
    content: str
    name: str | None = None
    call_id: str | None = None
    arguments: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class ToolCall:
    name: str
    arguments: Mapping[str, Any]
    call_id: str | None = None


@dataclass(frozen=True)
class ToolCallBatch:
    """Two or more tool calls proposed by one model response."""

    calls: tuple[ToolCall, ...]

    def __post_init__(self) -> None:
        if len(self.calls) < 2:
            raise ValueError("ToolCallBatch must contain at least two calls")


@dataclass(frozen=True)
class FinalAnswer:
    content: str


type Decision = ToolCall | ToolCallBatch | FinalAnswer


class ModelStreamErrorKind(StrEnum):
    """Stable reasons why a model stream ended without a usable decision."""

    CANCELLED = "cancelled"
    INCOMPLETE = "incomplete"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    PROTOCOL = "protocol"


class ModelStreamError(RuntimeError):
    """A failed stream together with text already shown to the caller."""

    def __init__(
        self,
        message: str,
        *,
        kind: ModelStreamErrorKind,
        partial_text: str,
        retryable: bool,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.partial_text = partial_text
        self.retryable = retryable


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    parameters: Mapping[str, Any]


class Model(Protocol):
    def decide(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolDefinition],
    ) -> Decision:
        """Choose a tool call or return a final answer."""
        ...


@runtime_checkable
class StreamingModel(Model, Protocol):
    """Optional model capability for incremental visible text."""

    def decide_stream(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolDefinition],
        *,
        on_text_delta: TextDeltaHandler,
        cancellation_token: CancellationToken | None = None,
    ) -> Decision:
        """Stream visible text and return one complete model decision."""
        ...


class Tool(Protocol):
    name: str
    description: str
    parameters: Mapping[str, Any]
    permission: ToolPermission
    supports_idempotency: bool

    def run(
        self,
        arguments: Mapping[str, Any],
        *,
        context: ToolExecutionContext | None = None,
    ) -> ToolResult:
        """Execute the tool and return a structured expected outcome."""
        ...


@runtime_checkable
class ManagedTool(Protocol):
    """Optional lifecycle implemented by tools that own external resources."""

    def start(self) -> None:
        """Acquire resources before the tool becomes available."""
        ...

    def close(self) -> None:
        """Release resources; repeated calls must be harmless."""
        ...


@dataclass(frozen=True)
class RunResult:
    answer: str
    steps: int
    messages: tuple[Message, ...]
