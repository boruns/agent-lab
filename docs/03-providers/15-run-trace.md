# 第 15 课：运行状态与完整轨迹

> **状态**：已完成（2026-12-14 离线验收）\
> **前置课程**：[第 14 课：流式响应、取消、部分输出和连接中断](14-streaming-responses.md)  
> **本课范围**：同步 Agent 的一次运行，记录模型轮次、工具提议、归并后的工具结果、终止状态和已观察到的 Token 用量  
> **非目标**：持久化、实时轨迹事件、重试细节、嵌套 Agent、预算、价格计算和 Provider 自动切换  
> **资料核对日期**：2026-12-14\
> **导航**：[课程总纲](../00-overview/curriculum.md) · [项目流程图](../00-overview/project-flow.md) · [上一课](14-streaming-responses.md) · 下一课为第 16 课「模型、工具、Token、金额和时间预算」

## 1. 本课解决的问题

现在 `Agent.run()` 成功时返回 `RunResult`，其中有答案、步数和消息历史。运行中断时，调用方收到异常。
如果要检查“模型有没有提议调用工具”“工具结果是否写回”“取消之前是否观察到用量”，还需要一份
在成功和失败时都能查看的结构化记录。

| 层 | 本课职责 |
| --- | --- |
| 模型 | 根据消息与工具定义产生回答或调用提议 |
| Agent Harness | 记录模型轮次、实际归并的工具结果和本次运行的结束原因 |
| Adapter | 将 Provider 响应解析为项目的 `Decision`，流式错误沿用第 14 课契约 |
| Transport | 在既有响应归一化处取得响应 ID、模型名称与已校验的 Token 用量 |
| 工具 | 在通过注册表、参数、权限和确认检查后执行并返回 `ToolResult` |
| Host | 接收完整运行快照，可结合 `RunResult.messages` 或捕获的异常检查结果 |
| 外部环境 | 提供响应或接受工具动作，其最终状态可以作为后续评测的依据 |

本课的“完整”指从一次模型轮次到运行终止的观察记录。消息历史继续用于后续模型推理，运行轨迹记录
发生了什么，便于测试与诊断。例如，答案写着 `14`，测试还可以检查结果消息与真实工具调用的 ID 是否匹配。
[Agent 评测中的轨迹与环境结果](https://www.anthropic.com/research/demystifying-evals-for-ai-agents)

## 2. 运行客服 Agent 的席位计算

这是[应用客服 Agent](../00-overview/curriculum.md#11-课程内实战应用客服-agent)的第一个场景。用户要给两个
工作区各分配 3 个编辑席位和 4 个访客席位，客服需要算出总数。本课验收客服给出的数字和计算过程，后续预算
课会重用这个请求。

`ScriptedModel` 提供固定决策，`CalculatorTool` 实际计算表达式。使用 `on_run_trace=traces.append`
接收终止快照，再通过工具结果事件的 `call_id` 找到对应的历史消息。

```bash
uv run python - <<'PY'
from agent_lab import Agent, CalculatorTool, FinalAnswer, ToolCall
from agent_lab.testing import ScriptedModel
from agent_lab.tracing import RunTrace, ToolResultTrace

question = "两个工作区各有 3 个编辑席位和 4 个访客席位，总共是多少个席位？"
expression = "2 * (3 + 4)"
calculator = CalculatorTool()
model = ScriptedModel([
    ToolCall(calculator.name, {"expression": expression}, call_id="call_calc"),
    FinalAnswer("一共需要 14 个席位。"),
])
traces: list[RunTrace] = []
with Agent(model, [calculator]) as agent:
    result = agent.run(question, on_run_trace=traces.append)

(trace,) = traces
(tool_event,) = (event for event in trace.events if isinstance(event, ToolResultTrace))
tool_message = next(
    message for message in result.messages
    if message.role == "tool" and message.call_id == tool_event.call.call_id
)
assert tool_event.call.call_id == "call_calc"
assert tool_message.content == "14"
print(result.answer)
print(f"{trace.status} · {trace.end_reason}")
for event in trace.events:
    print(event)
print(tool_message)
PY
```

终端显示「一共需要 14 个席位。」和 `succeeded · final_answer`。三个事件依次是模型提议调用计算器、工具结果、
模型给出最终回答。结果消息的 `call_id` 是 `call_calc`，内容是 `14`。检查这条消息可以确认计算器确实执行过。

## 3. 练习目标与流程

用同一实例化方式调用 `agent.run(question, on_run_trace=traces.append)` 可以接收快照。启用轨迹时，
每次运行从本地空事件列表开始，模型和工具共用第 1～14 课的控制循环。每次模型调用有独立的用量采集范围。

```mermaid
flowchart TD
    START[创建本次运行的事件列表] --> MODEL[调用模型并收集本轮已知用量]
    MODEL --> OBSERVE[记录模型轮次以及工具提议]
    OBSERVE --> ACTION{Agent 接收的决策}
    ACTION -- 最终回答 --> TERMINAL[生成终止快照]
    ACTION -- 单个或批次工具调用 --> TOOLS[走既有安全执行和历史归并]
    TOOLS --> TOOL_EVENT[按历史归并顺序记录工具结果]
    TOOL_EVENT --> MODEL
    START -. 已取消或已超时 .-> TERMINAL
    OBSERVE -. 模型错误或控制边界 .-> TERMINAL
    TOOLS -. 权限、确认或意外异常 .-> TERMINAL
    TERMINAL --> HOST[调用一次 on_run_trace]
    HOST --> RESULT[返回 RunResult 或重新抛出原异常]
```

席位计算的成功轨迹依次是 `ModelTurnTrace` 第 1 步、`ToolResultTrace` 第 1 步、`ModelTurnTrace` 第 2 步。
第一条和第二条都可通过 `call_id` 为 `call_calc` 的调用引用匹配到历史里的计算结果。第三条表示模型给出了
最终回答，快照的结束原因是 `FINAL_ANSWER`。假模型的两轮用量都是空元组。

## 4. 已提供的接口

[`tracing.py`](../../src/agent_lab/tracing.py) 提供冻结的数据类和枚举。`Agent.run()` 的关键字参数
`on_run_trace` 类型为 `RunTraceHandler | None`，默认值为 `None`。`RunTraceHandler` 接收一个 `RunTrace`
并返回 `None`。回调收到的 `events` 包含模型轮次和已写入历史的工具结果。每一轮模型事件带上该轮已观察到的用量。

| 对象 | 字段名 | 数据类型 | 默认值 | 含义 |
| --- | --- | --- | --- | --- |
| `RunTrace` | `status` | `RunStatus` | 必填 | 最终状态 |
| `RunTrace` | `end_reason` | `RunEndReason` | 必填 | 本次运行停止的原因 |
| `RunTrace` | `events` | `tuple[RunTraceEvent, ...]` | 必填 | 按观测顺序排列的轮次和工具结果 |
| `RunTrace` | `stream_error_kind` | `ModelStreamErrorKind \| None` | `None` | 流错误分类，包含经过 Agent 转换的流取消 |
| `ModelTurnTrace` | `step` | `int` | 必填 | 模型步数，从 `1` 开始 |
| `ModelTurnTrace` | `decision_kind` | `DecisionKind \| None` | 必填 | 决策类型，调用未产出决策时传 `None` |
| `ModelTurnTrace` | `calls` | `tuple[ToolCallRef, ...]` | `()` | 模型提议的调用，保持原始顺序 |
| `ModelTurnTrace` | `usage` | `tuple[ModelUsage, ...]` | `()` | 当前轮观察到的用量记录，空元组表示未知 |
| `ToolResultTrace` | `step` | `int` | 必填 | 发出该调用的模型步数 |
| `ToolResultTrace` | `call` | `ToolCallRef` | 必填 | 对应的调用引用 |
| `ToolResultTrace` | `error_kind` | `ToolErrorKind \| None` | `None` | 预期失败的类别，成功时为 `None` |

`RunTraceEvent` 包含 `ModelTurnTrace` 和 `ToolResultTrace` 两种形式。`DecisionKind` 的值为
`final_answer`、`tool_call` 和 `tool_call_batch`。调用引用与用量的字段如下。

| 对象 | 字段名 | 数据类型 | 默认值 | 含义 |
| --- | --- | --- | --- | --- |
| `ToolCallRef` | `name` | `str` | 必填 | 公开工具名 |
| `ToolCallRef` | `call_id` | `str \| None` | 必填 | 原始调用 ID，兼容旧决策的 `None` |
| `ModelUsage` | `response_id` | `str` | 必填 | 已校验的 Provider 响应 ID |
| `ModelUsage` | `model` | `str` | 必填 | 响应中报告的模型名 |
| `ModelUsage` | `input_tokens` | `int` | 必填 | 输入 Token 数 |
| `ModelUsage` | `output_tokens` | `int` | 必填 | 输出 Token 数 |
| `ModelUsage` | `total_tokens` | `int` | 必填 | 输入和输出 Token 总数 |
| `ModelUsage` | `cached_tokens` | `int` | `0` | 已校验用量里的缓存输入 Token 数 |
| `ModelUsage` | `reasoning_tokens` | `int` | `0` | 已校验用量里的推理输出 Token 数 |

状态和结束原因必须按下表配对。表中的枚举值均为字符串，使用名称大写的枚举成员构造快照。

| 运行怎样结束 | `status` 固定值 | `end_reason` 固定值 |
| --- | --- | --- |
| 返回 `RunResult` | `succeeded` | `final_answer` |
| 抛出 `AgentCancelledError` | `cancelled` | `cancelled` |
| 抛出 `AgentTimeoutError` | `failed` | `timeout` |
| 抛出 `StepLimitExceeded` | `failed` | `step_limit` |
| 抛出其他 `ModelStreamError` | `failed` | `model_stream_error` |
| 抛出其余运行期 `Exception` | `failed` | `error` |

对于流取消，沿 `AgentCancelledError.__cause__` 读取 `ModelStreamError.kind`。其他流错误直接读取
`kind`。普通取消和其他异常的 `stream_error_kind` 使用 `None`。已发布的流式文本仍通过第 14 课的回调与
异常获取，轨迹字段里只记录决策、调用引用、稳定错误类别和用量。

## 5. 本课要修改的文件

| 文件 | 修改内容 |
| --- | --- |
| [`src/agent_lab/agent.py`](../../src/agent_lab/agent.py) | 接入轨迹回调，在既有循环记录事件并在终止后生成快照 |
| [`src/agent_lab/tracing.py`](../../src/agent_lab/tracing.py) | 在现有数据类型旁实现本轮用量收集与上报 |
| [`src/agent_lab/deepseek.py`](../../src/agent_lab/deepseek.py) | 从已有 `_record_response()` 上报已验证的用量，保留 `record_call` 原行为 |
| [`tests/test_run_trace.py`](../../tests/test_run_trace.py) | 已提供离线验收用例，保留测试断言 |

本课使用已有的 Python 标准库和项目依赖。配置沿用仓库现状，练习与验收无需 API Key。

## 6. 实现步骤

### 第一步：在一次运行结束时发布快照

`Agent.run()` 负责参数校验与终止快照，模型和工具继续通过 `_run()` 中的同一个循环执行。
`timeout < 0` 会在调用 `_run()` 前抛出 `ValueError`。合法运行即使在第一次模型调用前被取消或超时，
也会发布一份 `events=()` 的终止快照。

传入 `on_run_trace` 时，`Agent.run()` 按第 4 节的状态表生成 `RunTrace` 并调用回调一次。核心运行失败时，
即使回调也抛出普通异常，仍会重新抛出核心运行的原异常。核心运行成功时，回调异常可以传播给调用方，
已经交付的快照仍描述这次核心运行成功。[Agent.run 实现](../../src/agent_lab/agent.py)

### 第二步：记录模型轮次和工具结果

启用轨迹时，`Agent.run()` 为本次运行创建独立的事件列表，结束时把它转成元组填充 `RunTrace.events`。

1. `_run()` 在模型派发的 `finally` 中记录 `ModelTurnTrace`，在轮末取消及超时检查前保留已观察到的决策。派发抛出异常时，事件的 `decision_kind` 为 `None`，原异常继续传播。
2. 对单个调用记录一个 `ToolCallRef`，对批次按原始顺序记录所有调用。最终回答的 `calls` 使用空元组。
3. 在工具结果实际归并到历史后记录 `ToolResultTrace`。参数不合法但已写入 `ToolResult.failure(...)` 时也记一条，保留 `ToolErrorKind.INVALID_ARGUMENTS`。若权限或确认阻止了调用，轨迹保留提议与运行结束原因。
4. 并行批次使用既有的稳定归并顺序。仅在主线程记录已归并的结果。工具执行异常使批次提前退出时，轨迹可能只有模型提议，不能据此断定其他工具是否已经执行。

### 第三步：把已校验用量关联到正确的一轮

DeepSeek 文档说明 `response.completed` 携带完整响应和用量。仓库已有的 `_record_response()` 同时用于
普通响应和流完成事件，也是本课接入采集的明确位置。传输中断或取消时可能没有该记录。
[DeepSeek Responses API Streaming](https://api-docs.deepseek.com/guides/responses_api/#streaming)

1. `Agent._run()` 在派发一次 `decide()` 或 `decide_stream()` 前进入 `capture_model_usage()`。启用轨迹时，模块级 `ContextVar` 指向本轮的新列表。退出时，上下文管理器用 `set()` 返回的 token 恢复上一值。
2. Transport 的 `_record_response()` 验证响应 ID、模型名称与用量。`record_model_usage()` 将转换后的 `ModelUsage` 追加到当前轮列表。已有的 `record_call` 回调仍接收 `ProviderCallRecord`。
3. Agent 在模型派发的 `finally` 中把列表转成 `usage` 元组。即使 Adapter 解析失败、没有得到 `Decision`，已校验的用量仍随 `decision_kind=None` 的模型事件写入终止快照。
4. 当前轮没有观察到已校验记录时，`usage=()` 表示未知。假模型、早期 SDK 失败和在完成事件前取消的流属于这种情况。

作用域在工具执行和 `on_run_trace` 回调前结束。关闭轨迹时，当前模型调用使用 `None` 作为收集器，
仍可通过原有的 `record_call` 观察用量。
[Python 3.12 `contextvars`](https://docs.python.org/3.12/library/contextvars.html)

`capture_model_usage()` 由 `@contextmanager` 装饰，返回类型使用 Python 3.12 的三参数 `Generator`。
类型存根已将这个装饰器的 `Iterator` 标注重载标为弃用。
[Ruff `UP052` 规则说明](https://docs.astral.sh/ruff/rules/context-manager-iterator/)

### 第四步：给客服的席位计算加上轨迹

第 2 节跑通了从席位计算到终止快照的成功路径。再把固定决策换成申请修改席位上限，用只读权限运行同一个
Agent。下例用 `RecordingTool` 模拟写工具，`tool.calls` 可以直接确认工具是否执行过。

```bash
uv run python - <<'PY'
from agent_lab import Agent, ToolCall, ToolPermission, ToolPermissionDeniedError
from agent_lab.testing import RecordingTool, ScriptedModel
from agent_lab.tracing import ModelTurnTrace, RunEndReason, RunStatus, RunTrace

tool = RecordingTool("change_seat_limit", "updated", permission=ToolPermission.WRITE)
model = ScriptedModel([ToolCall(tool.name, {"limit": 14}, call_id="call_change_limit")])
traces: list[RunTrace] = []
with Agent(model, [tool], allowed_permissions=(ToolPermission.READ,)) as agent:
    try:
        agent.run("把我的工作区席位上限改成 14。", on_run_trace=traces.append)
    except ToolPermissionDeniedError as error:
        print(type(error).__name__)
    else:
        raise AssertionError("写工具应被权限检查拒绝")

(trace,) = traces
(event,) = trace.events
assert isinstance(event, ModelTurnTrace)
assert event.calls[0].call_id == "call_change_limit"
assert trace.status is RunStatus.FAILED
assert trace.end_reason is RunEndReason.ERROR
assert tool.calls == []
print(f"{trace.status} · {trace.end_reason}")
print(event)
print(f"工具执行次数 {len(tool.calls)}")
PY
```

终端应显示 `ToolPermissionDeniedError`、`failed · error` 和 `工具执行次数 0`。轨迹只有一条模型轮次，
其中保留了修改席位的工具提议。权限检查先于工具执行，因此事件列表停在工具提议。

下面的命令只运行这两条路径的离线测试。

```bash
uv run pytest tests/test_run_trace.py -k 'calculator_result_and_trace_associate_the_same_call or permission_failure_keeps_proposal_without_a_tool_result'
```

## 7. 验证命令与完成标准

```bash
uv run pytest --ignore=tests/test_run_trace.py
uv run pytest tests/test_run_trace.py
uv run pytest
uv run ruff check .
uv run ruff format --check .
git diff --check
```

2026-12-14 完成验收。实跑了两段客服示例，席位计算得到 `14` 并匹配 `call_calc`，未获授权时保留
`call_change_limit` 的提议且写工具执行次数为 `0`。第 15 课 13 项测试通过，前 14 课的 100 项回归测试
通过。全量离线通过 113 项测试和 42 个子测试，Ruff、格式检查和 `git diff --check` 均通过。

验收覆盖以下边界。

- 计算器结果与模型调用可通过 `call_id` 关联，消息历史与 `RunResult` 的含义保持一致。
- 批次结果按原调用顺序记录，权限拒绝时没有工具结果，参数校验失败时有分类正确的预期结果。
- 成功、取消、超时、步数耗尽和失败得到正确的终止快照。流取消与断流仍保留原先的异常链和 `partial_text`。
- 普通响应与流完成事件都能关联已知用量，缺失用量保持未知，既有 `record_call` 回调继续正常工作。
- 轨迹回调至多被调用一次，且不会覆盖已发生的核心运行异常。所有用例均在离线环境运行。

## 8. 思考题

1. 为什么客服答对了 `14`，还要检查工具结果才能确认它确实算过席位？
2. 为什么工具提议与工具结果需要分别记录？整批 preflight 拒绝时二者怎样体现？
3. 为什么流取消或断流之后用量可能未知？用 `0` 代替未知会如何影响下一课预算？
4. 为什么 Adapter 解析失败时，Transport 先前取得的用量仍应对应到当前轮？
5. 为什么并行批次的轨迹顺序应与历史的归并顺序一致？
6. 为什么 `partial_text` 继续交给第 14 课的回调与错误对象？
