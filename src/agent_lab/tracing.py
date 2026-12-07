"""Provider-neutral records for a single Agent run."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from .contracts import ModelStreamErrorKind, ToolErrorKind


class RunStatus(StrEnum):
    SUCCEEDED = "succeeded"
    CANCELLED = "cancelled"
    FAILED = "failed"


class RunEndReason(StrEnum):
    FINAL_ANSWER = "final_answer"
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"
    STEP_LIMIT = "step_limit"
    MODEL_STREAM_ERROR = "model_stream_error"
    ERROR = "error"


class DecisionKind(StrEnum):
    FINAL_ANSWER = "final_answer"
    TOOL_CALL = "tool_call"
    TOOL_CALL_BATCH = "tool_call_batch"


@dataclass(frozen=True)
class ToolCallRef:
    name: str
    call_id: str | None


@dataclass(frozen=True)
class ModelUsage:
    response_id: str
    model: str
    input_tokens: int
    output_tokens: int
    total_tokens: int
    cached_tokens: int = 0
    reasoning_tokens: int = 0


@dataclass(frozen=True)
class ModelTurnTrace:
    step: int
    decision_kind: DecisionKind | None
    calls: tuple[ToolCallRef, ...] = ()
    usage: tuple[ModelUsage, ...] = ()


@dataclass(frozen=True)
class ToolResultTrace:
    step: int
    call: ToolCallRef
    error_kind: ToolErrorKind | None = None


type RunTraceEvent = ModelTurnTrace | ToolResultTrace


@dataclass(frozen=True)
class RunTrace:
    status: RunStatus
    end_reason: RunEndReason
    events: tuple[RunTraceEvent, ...]
    stream_error_kind: ModelStreamErrorKind | None = None


type RunTraceHandler = Callable[[RunTrace], None]
