# 第 14 课：流式响应、取消、部分输出和连接中断

> **状态**：已完成（2026-12-07 离线验收）  
> **前置课程**：[第 13 课：多个工具调用的顺序与并行策略](13-parallel-tool-calls.md)  
> **本课范围**：同步、非 Thinking 的 DeepSeek Responses 语义事件流；文本增量、终止事件、协作式取消、连接中断和完整 Decision 归并  
> **非目标**：异步 I/O、Thinking 内容展示、断线续传、自动重试、流式 UI、边生成边执行工具、预算和完整运行轨迹  
> **资料核对日期**：2026-12-07  
> **导航**：[课程总纲](../00-overview/curriculum.md) · [文档中心](../README.md) · [上一课](13-parallel-tool-calls.md) · [下一课](15-run-trace.md)

## 1. 本课解决的问题

第 10～13 课都使用非流式请求。Transport 等待 Provider 生成完整 response，Adapter 一次性解析，
Agent 在这段时间里没有可展示的文本，也不能在事件之间响应取消：

```text
请求 → 等待完整 HTTP 响应 → parse_response → Decision
```

流式响应把一次模型调用拆成按顺序到达的语义事件：

```text
response.created
response.output_text.delta: "上"
response.output_text.delta: "海"
response.output_text.delta: "天气"
response.completed: 完整 response + usage
```

这引入了四个不能靠“循环打印 delta”解决的问题：

1. 哪些事件可以立即展示，哪些必须等完整响应后才能信任；
2. 用户取消时谁检查信号、谁关闭 HTTP 流、已展示文本如何保留；
3. 连接在终止事件前断开时，部分文本不能被伪装成完整回答；
4. 工具参数也会分片到达，但不完整 JSON 绝不能提前触发工具。

本课建立下面的边界：

```text
Agent.run(on_text_delta=...)
  ↓ 选择 StreamingModel
DeepSeekResponsesAdapter.decide_stream
  ↓ 构造 stream=true 请求并消费普通 Mapping 事件
DeepSeekResponsesTransport.stream_response
  ↓ 迭代 SDK Stream，归一化事件，finally 关闭连接
OpenAI Python SDK → DeepSeek Responses API SSE
```

模型生成事件；Transport 拥有 SDK 和 HTTP 流；Adapter 拥有事件协议与 Decision 归并；Agent/Harness
拥有是否启用流式能力、取消映射和最终历史；Host 的 `on_text_delta` 回调只负责展示增量文本。工具仍然
只能在完整 `Decision` 返回 Agent 后执行。

## 2. 当前 Provider 事实与项目策略

需要把易变的产品事实和长期工程策略分开：

| 类型 | 本课采用的结论 |
| --- | --- |
| DeepSeek 当前产品事实 | 请求字段 `stream` 为布尔值 `true` 时返回 SSE。SSE 的 `event` 行标识事件种类，`data` JSON 包含字符串字段 `type` 和递增的整数 `sequence_number`。终止事件为 `response.completed`、`response.incomplete` 或 `response.failed`，没有 `[DONE]` 帧。成功调用的用量位于 `response.completed` 携带的完整响应中 |
| OpenAI Python SDK 当前接口 | `client.responses.create(..., stream=True)` 返回可同步迭代且可 `close()` 的流对象；每个 SDK 事件可通过 `model_dump(mode="json")` 转为普通 JSON 兼容数据 |
| 项目长期工程策略 | SDK 类型只停留在 Transport；只有 `response.output_text.delta` 可以立即交给显示回调；完整 response 才能形成 `Decision`；任何无终止事件的 EOF 都视为中断；工具参数 delta 绝不提前执行 |

DeepSeek 文档说明终止事件携带完整响应。Adapter 只累积面向用户的可见文本，最终复用第 12～13 课的
`parse_response()`。这让非流式和流式路径共享同一套 Function Call 与批次校验。
[DeepSeek Responses API 流式示例](https://api-docs.deepseek.com/api/create-response/) · [OpenAI Python SDK 流实现](https://github.com/openai/openai-python/blob/main/src/openai/_streaming.py)

## 3. 为什么 delta 不是最终答案

`response.output_text.delta` 适合降低用户感知延迟，但它只代表“目前收到的文本片段”。下面几种情况
都不能把已拼接文本写成成功的 assistant 历史：

- 用户在中途取消；
- 网络在终止事件前断开；
- Provider 最终发送 `response.incomplete`；
- Provider 最终发送 `response.failed`；
- 事件序号重复、跳号或倒退；
- 终止 response 与先前文本 delta 不一致。

因此本课区分两个值：

| 名称 | 数据类型 | 所有者 | 含义 |
| --- | --- | --- | --- |
| `partial_text` | `str` | Adapter / 错误对象 | 已经通过回调展示的文本，可能不完整，不能当作成功历史 |
| `FinalAnswer.content` | `str` | 完整终止 response 的解析结果 | 只有 `response.completed` 通过现有解析和一致性检查后才成立 |

流式输出是一种可观察过程，最终回答是一项已经验证的结果。两者不能共用“只要有字符串就成功”的
判定。

## 4. 项目自有流式协议

[`src/agent_lab/contracts.py`](../../src/agent_lab/contracts.py) 定义了以下 Provider 中立类型。

### 4.1 文本回调

```python
type TextDeltaHandler = Callable[[str], None]
```

Adapter 每收到一个合法、非空的 `response.output_text.delta`，按到达顺序调用一次回调。回调由 Host
提供，可以打印、更新 UI 或记录测试数据；回调不拥有 Provider 流，也不能批准或执行工具。

### 4.2 流错误

```python
class ModelStreamErrorKind(StrEnum):
    CANCELLED = "cancelled"
    INCOMPLETE = "incomplete"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    PROTOCOL = "protocol"
```

`ModelStreamError` 的字段如下：

| 字段名 | 数据类型 | 必填 | 含义 |
| --- | --- | --- | --- |
| `kind` | `ModelStreamErrorKind` | 是 | 稳定的项目错误分类 |
| `partial_text` | `str` | 是 | 抛错前已经发布的可见文本，可以是空字符串 |
| `retryable` | `bool` | 是 | 是否允许更高层策略考虑重试，不表示本课会自动重试 |

取消不是 Provider 失败；不完整也不等于连接中断。用稳定枚举区分这些原因，后续轨迹和预算课程才
能做正确记录。

### 4.3 可选 StreamingModel 能力

```python
@runtime_checkable
class StreamingModel(Model, Protocol):
    def decide_stream(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolDefinition],
        *,
        on_text_delta: TextDeltaHandler,
        cancellation_token: CancellationToken | None = None,
    ) -> Decision: ...
```

`Model.decide()` 仍是所有模型的基础契约。`StreamingModel` 是可选能力，避免要求 `ScriptedModel` 和
未来所有 Adapter 都假装支持网络流。

## 5. Transport：归一化并确保关闭 SDK 流

Transport 输出可关闭的生成器，每次产生一个普通 Mapping。

```python
def stream_response(
    self,
    payload: Mapping[str, Any],
) -> Generator[Mapping[str, Any], None, None]: ...
```

实现必须遵守下面的资源边界：

```text
调用 SDK create(stream=True)
  ↓
逐个 SDK event.model_dump(mode="json")
  ↓
yield 普通 Mapping
  ↓
正常完成 / Adapter 取消 / 解析异常 / SDK 迭代异常
  ↓
finally: sdk_stream.close()
```

连接错误既可能发生在 `responses.create()`，也可能发生在流已经产生若干事件后的下一次迭代。
两处都要复用第 11 课的稳定 `ProviderTransportError` 分类。不要只包住创建流的那一行。

当事件类型为 `response.completed` 时，Transport 从字段 `response` 读取完整对象，并按非流式路径的
相同规则生成 `ProviderCallRecord`。`create_response()` 和 `stream_response()` 都经由 `_create()`
打开请求，并用 `_record_response()` 校验响应 ID、模型名称和用量。流中读取遇到的 SDK 异常也走同一套
错误映射。

Transport 不解释文本 delta、不拼接工具参数，也不决定是否执行工具。

## 6. Adapter：一个有终止状态的事件状态机

`DeepSeekResponsesAdapter.decide_stream()` 负责语义状态机。

### 6.1 请求与资源生命周期

1. 复用 `build_request()` 构造普通请求；
2. 复制请求并把字段 `stream` 的值设为 `true`，不要修改调用者传入对象；
3. 调用 `StreamingProviderTransport.stream_response()`；
4. 无论成功、取消或异常，都调用返回事件流的 `close()`；
5. 没有流式能力的 Transport 应清晰失败，不能静默退回非流式请求。

### 6.2 序号与事件字段

每个事件都必须包含：

| 字段名 | 数据类型 | 必填 | 约束 |
| --- | --- | --- | --- |
| `type` | `str` | 是 | 非空事件类型 |
| `sequence_number` | `int` | 是 | 不能是 `bool`；第一项为 `0`，之后严格加 `1` |

重复、倒退或跳号意味着本地无法证明事件序列完整，应抛出 `kind=PROTOCOL` 的
`ModelStreamError`，并保留此前 `partial_text`。

这些规则检查 Adapter 收到的 Mapping。使用本仓库锁定的 OpenAI Python SDK 3.37.0 做离线 HTTP 模拟时，
SDK 会把字段完整的文本事件中的 JSON `true` 转成整数 `1`，随后才交给 Transport 归一化。
原始 JSON 的严格类型校验需要在 SDK 转换前完成。

### 6.3 文本事件

对 `response.output_text.delta`：

1. 字段 `delta` 必须是字符串；
2. 非空值追加到本地片段列表；
3. 按同一顺序调用 `on_text_delta(delta)`；
4. 回调返回后再次检查取消信号。

不要对 `response.output_text.done` 再次发布完整文本，否则用户会看到重复内容。

### 6.4 终止事件

| 事件类型 | Adapter 行为 | 错误分类 | `retryable` |
| --- | --- | --- | --- |
| `response.completed` | 调用 `parse_response()`，将 `FinalAnswer` 的内容与 delta 拼接结果核对后，返回完整 `Decision` | 无 | 不适用 |
| `response.incomplete` | 用 `incomplete_details.reason` 补充错误消息 | `INCOMPLETE` | `False` |
| `response.failed` | 用 `error.code` 补充错误消息 | `FAILED` | `False` |
| 事件流在终止事件前 EOF | 不返回部分回答 | `INTERRUPTED` | `True` |
| Transport 创建或读取流时抛出可重试错误 | 用 `ModelStreamError` 包装并保留原始异常为 cause | `INTERRUPTED` | `True` |
| Transport 报告协议错误 | 保留原始异常和已经发出的文本 | `PROTOCOL` | `False` |
| Transport 报告其他不可重试错误 | 保留原始异常和已经发出的文本 | `FAILED` | `False` |

三种终止事件都要求 `response` 是 Mapping，其中 `status` 是与事件类型对应的字符串。
终止响应结构不合法、`parse_response()` 拒绝内容或最终文本不一致时，流错误的种类为 `PROTOCOL`。

本课不自动重试。流式请求一旦已经向用户发布文本，盲目重试会重复显示片段；是否清空 UI、从头
重试或展示“连接中断”必须由后续 Host 策略明确决定。

### 6.5 允许但不发布的事件

本课应识别并跳过当前范围内不需要展示的生命周期事件，例如：

- `response.created`；
- `response.in_progress`；
- `response.output_item.added` 和 `response.output_item.done`；
- `response.content_part.added` 和 `response.content_part.done`；
- `response.output_text.done`；
- `response.function_call_arguments.delta` 和 `response.function_call_arguments.done`。

未知事件不能静默忽略，应 fail closed 为 `PROTOCOL`。Thinking 的 reasoning 事件属于本课非目标；
如果出现，也应明确拒绝，而不是把思维链当成最终回答展示。

## 7. 为什么工具参数不能边流边执行

Function Call 参数会通过 `response.function_call_arguments.delta` 分片到达。例如：

```text
delta 1: {"city":
delta 2: "Shanghai"
delta 3: }
```

任何中间片段都不是可信的完整参数。即使某一时刻刚好能解析成 JSON，后续事件仍可能改变内容，
整个 response 也可能最终失败。提前执行会制造三个问题：

- 后续协议错误发生时，工具副作用已经产生；
- 写工具可能绕过完整批次 preflight 与确认；
- 重放时无法证明实际执行参数等于终止 response 中的参数。

本课只消费这些参数事件来维持合法序列，不向文本回调发布，也不触发工具。收到
`response.completed` 后，Adapter 直接解析终止事件携带的完整 response；第 12～13 课的 JSON、
`call_id`、批次和 preflight 规则随后照常生效。

## 8. 取消与连接关闭的职责

取消采用已有的 `CancellationToken`，但各层职责不同：

| 层 | 职责 |
| --- | --- |
| Host | 调用 `CancellationToken.cancel()`，并决定如何显示已经收到的部分文本 |
| Agent/Harness | 选择流式模型；把流取消映射为 `AgentCancelledError`；不把部分文本写成成功历史 |
| Adapter | 请求前及事件之间检查 token；抛出携带 `partial_text` 的 `ModelStreamError` |
| Transport | 在消费方停止迭代时通过 `finally` 关闭 SDK 流和 HTTP 连接 |
| SDK / 外部环境 | 尽快停止继续读取；远端是否已经生成更多 Token 不由本地绝对保证 |

取消是协作式边界，不是回滚。已经通过回调展示的字符不能“从现实中撤销”；本课只保证它们不会
被记录为完成的 assistant 消息。

同步读取阻塞期间，Adapter 要等 SDK 返回下一个事件、结束或超时后才能再次检查取消信号。
`Agent.run(timeout=...)` 在模型轮次的前后检查运行截止时间，SDK 的 HTTP 超时约束单次请求和读取。

## 9. Agent 如何选择流式能力

`Agent.run()` 新增可选参数：

| 参数名 | 数据类型 | 默认值 | 含义 |
| --- | --- | --- | --- |
| `on_text_delta` | `TextDeltaHandler | None` | `None` | 为 `None` 时继续调用 `Model.decide()`；传入回调时要求模型实现 `StreamingModel` |

`_decide_streaming()` 的实现要求：

1. 确认模型满足 `StreamingModel`，否则抛出 `TypeError`；
2. 把当前历史、Registry definitions、回调和 token 传给 `decide_stream()`；
3. 正常完成时返回 `Decision`，后续 Agent 循环与非流式路径完全相同；
4. 捕获 `kind=CANCELLED` 的 `ModelStreamError`，转换为
   `AgentCancelledError(partial_text=error.partial_text)` 并保留 cause；
5. 其他 `ModelStreamError` 原样传播，让更高层看到不完整、失败、中断或协议错误。

Agent 不解析 Provider 事件，也不拼接 delta。最终 `Decision` 仍只消耗一个 Agent step。

## 10. 本课的代码与测试

- `src/agent_lab/contracts.py`：`TextDeltaHandler`、`ModelStreamErrorKind`、`ModelStreamError` 和 `StreamingModel`；
- `src/agent_lab/deepseek.py`：SDK Stream 协议、事件归一化、关闭连接和用量记录；
- `src/agent_lab/providers.py`：可关闭的 Provider 事件流协议与 `decide_stream()` 状态机；
- `src/agent_lab/agent.py`：`on_text_delta` 路由和流取消错误映射；
- `tests/test_streaming_responses.py`：完全离线的 Transport、Adapter、取消、部分输出和 Agent 接入测试。

可以单独运行本课用例。

```bash
uv run pytest tests/test_streaming_responses.py
```

验收用例使用预设事件、假 Transport 或假模型运行，无需 API Key。

## 11. 实现步骤

### 第一步：归一化 SDK 事件并可靠关闭连接

实现 `DeepSeekResponsesTransport.stream_response(payload)`：

1. 调用 `responses.create(**dict(payload))` 获取 SDK Stream；
2. 把创建阶段和迭代阶段的 SDK 异常映射到现有 `ProviderTransportError`；
3. 对每个 SDK 事件调用 `model_dump(mode="json")`；
4. 验证结果是 Mapping，再向上游 yield；
5. 在 `finally` 中无条件调用 SDK Stream 的 `close()`；
6. 遇到 `response.completed` 时，从字段 `response` 复用非流式用量校验和 `record_call`；
7. 不在 Transport 拼接文本或解释 Function Call。

建议先提取私有 response 记录 helper，再实现 generator，减少重复代码。

### 第二步：实现 Adapter 事件状态机

实现 `DeepSeekResponsesAdapter.decide_stream(...)`：

1. 构造字段 `stream` 的值为 `true` 的请求；
2. 获取并最终关闭 `ProviderEventStream`；
3. 从 `0` 开始严格检查连续 `sequence_number`；
4. 只把合法 `response.output_text.delta` 交给回调并累积 `partial_text`；
5. 在请求前、每个事件前以及回调后检查取消；
6. 按第 6.4 节处理三种终止事件；
7. EOF 或 Transport 迭代错误转换为保留部分文本的 `ModelStreamError`；
8. 对 completed 的完整 response 复用 `parse_response()`；
9. 不从 Function Call 参数 delta 构造或执行工具；
10. 未知、缺字段或错序事件全部 fail closed。

错误消息应包含终止状态、序号或 Provider 错误的关键上下文，但不得包含 API Key。

### 第三步：接入 Agent/Harness

实现 `Agent._decide_streaming(...)`：

1. 保留脚手架的 `StreamingModel` 能力检查；
2. 调用模型的 `decide_stream()`；
3. 把流取消转换为携带相同 `partial_text` 的 `AgentCancelledError`；
4. 其他模型流错误不伪装成正常回答；
5. 不在这里解析事件或修改最终 `Decision`。

### 第四步：离线验收

先确认此前课程没有回归：

```bash
uv run pytest --ignore=tests/test_streaming_responses.py
```

完成实现后运行：

```bash
uv run pytest tests/test_streaming_responses.py
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

所有命令都必须离线运行，不需要 API Key。

## 12. 边界条件检查表

- 空字符串 delta 不重复通知 Host；
- Adapter 收到的 `sequence_number` 不能是 `bool`，不能重复、跳号或倒退；
- `delta` 不是字符串时 fail closed；
- `response.completed` 缺少完整 response 时 fail closed；
- 文本 delta 与完整 `FinalAnswer` 不一致时 fail closed；
- Function Call 可以没有文本 delta，但必须从完整终止 response 解析；
- 取消前已经发布的文本保存在错误对象中，但不进入成功历史；
- EOF 不能被当作正常结束；
- SDK 创建异常和中途迭代异常都经过稳定错误映射；
- 所有结束路径都关闭 SDK Stream 与 ProviderEventStream；
- 本课不自动重试已经发布过部分文本的请求；
- 本课不执行真实 DeepSeek 调用。

## 13. 完成标准

- Host 能按顺序收到文本 delta，Agent 最终仍返回完整 `RunResult`；
- 非流式调用在没有回调时保持原行为；
- completed、incomplete、failed、EOF 和取消具有不同的稳定语义；
- 部分文本不会被误写为完成的 assistant 历史；
- 连接在成功、取消、协议错误和 SDK 异常时都被关闭；
- 流式 Function Call 只在完整终止 response 后形成 `ToolCall` 或 `ToolCallBatch`；
- Provider SDK 类型没有进入 Adapter、Agent、Registry 或工具层；
- 第 1～13 课回归测试继续通过；
- Ruff、格式检查和 `git diff --check` 通过。

## 14. 思考题

1. 为什么已经显示给用户的 `partial_text` 不能自动成为成功历史？
2. 为什么 EOF 与 `response.completed` 必须有不同语义？
3. 为什么取消后关闭本地连接仍不能保证 Provider 没有继续生成或计费？
4. 为什么 Function Call 参数即使中途看起来是合法 JSON，也不能提前执行？
5. 为什么流式和非流式路径应该共享最终 `parse_response()`？
6. 已经发布部分文本后自动重试会带来哪些重复、关联和用户体验问题？

## 15. 代码走读

从 `test_text_deltas_are_published_and_terminal_response_is_authoritative` 开始。测试用假的事件流依次
提供 `"hel"`、`"lo"` 和一个完整回答 `"hello"`，再断言回调的接收顺序和最终 `FinalAnswer`。
[流式响应测试](../../tests/test_streaming_responses.py)

1. `Agent.run()` 看到 `on_text_delta`，通过 `_decide_streaming()` 将当前 `history`、工具定义、回调和
   token 交给模型。一轮流式读取最后形成一个 Agent step。[Agent](../../src/agent_lab/agent.py)
2. `decide_stream()` 复用请求构造逻辑并打开事件流。`stream_response()` 每次读取一个 SDK 事件，
   转成普通 Mapping 后交回 Adapter。退出时，Adapter 的 `with closing(events)` 调用生成器的
   `close()`，生成器再进入 `finally` 关闭 SDK 流。[Adapter](../../src/agent_lab/providers.py) · [Transport](../../src/agent_lab/deepseek.py)
3. Adapter 验证序号和事件类型，把 `"hel"`、`"lo"` 交给回调，并暂存在 `fragments`。完成事件到达后，
   Transport 先记录用量，Adapter 再运行 `parse_response()`，核对完整回答等于 `"".join(fragments)`。
   Agent 收到 `FinalAnswer("hello")` 后才追加一条 assistant 消息。[同步流式流程图](../00-overview/project-flow.md#32-同步流式响应)
4. 如果终止响应携带 Function Call，Agent 收到完整 `ToolCall` 或 `ToolCallBatch` 才执行注册表、参数和
   权限检查。运行结果按 `call_id` 写回历史，下一轮请求带上调用和结果。[工具回路](../00-overview/project-flow.md#2-全项目端到端主流程)

把成功用例的终止事件删掉，Host 仍然会收到 `"hel"` 和 `"lo"`。接下来读取到 EOF 时，Adapter 会抛出
`INTERRUPTED`，错误携带 `partial_text="hello"`。如果 Host 在收到 `"hel"` 后取消，Adapter 会在
下一次读取前退出，Agent 抛出携带 `partial_text="hel"` 的 `AgentCancelledError`。

## 16. 验收记录

2026-12-07 的离线验收结果如下。

- 第 14 课通过 13 项测试，第 1～13 课通过 87 项回归测试。
- 全量通过 100 项测试和 42 个子测试，Ruff、格式检查和 `git diff --check` 通过。
- 另用 `httpx2.MockTransport` 向实际 SDK 提供内存中的 SSE 帧，核对了终止状态、断线、取消、回调异常后的关闭，以及计算器调用和结果回写。测试全程使用离线数据。
- 开始第 15 课前已复跑本课 13 项测试及全量 100 项测试和 42 个子测试，Ruff、格式检查和 `git diff --check` 均通过。

## 17. 官方参考

- [DeepSeek Responses API](https://api-docs.deepseek.com/api/create-response/)
- [DeepSeek Responses API Guide：Streaming](https://api-docs.deepseek.com/guides/responses_api/)
- [OpenAI Python SDK Responses resource](https://github.com/openai/openai-python/blob/main/src/openai/resources/responses/responses.py)
- [OpenAI Python SDK stream implementation](https://github.com/openai/openai-python/blob/main/src/openai/_streaming.py)

## 18. 思考题参考答案

### 1. 已经显示的 `partial_text` 为什么不能自动成为成功历史？

回调只表明 Host 收到了若干片段。比如显示了 `"hel"` 后中断，模型既可能想回答 `"hello"`，也可能
最终请求工具。本项目等到 `response.completed`，用完整响应形成 `Decision`，再由 Agent 写入对应历史。
中断时的 `partial_text` 留在错误对象，Host 可以用它展示本次运行进度。

### 2. EOF 和 `response.completed` 为什么要区分？

EOF 表示本地已经读不到更多数据，正常关闭和网络断开都可能读到 EOF。`response.completed` 是本课
读取的成功终止事件，包含供 Adapter 校验的完整响应。即使已收到的文字看起来完整，终止事件之前的 EOF
仍归为 `INTERRUPTED`，这样调用方能区分完整结果与中断。

### 3. 关闭本地连接为什么不能证明远端停止生成或计费？

取消信号在本地生效，Transport 关闭本地流。远端是否已生成更多 Token、何时察觉断开，由外部服务处理。
客户端也可能在收到用量前就关闭连接。这时手里只有已观察到的事件，用量应记为未知。

### 4. 函数参数片段已经是合法 JSON，为什么还要等待？

JSON 语法正确只能证明当前片段可解析。后续事件可能提供不同的终止参数，整轮也可能失败。
只有完整终止响应才能给出可关联的 `call_id`、函数名和参数。Agent 随后按注册表、Schema、权限和确认
决定是否执行，批次调用也要先完成整批 preflight。

### 5. 为什么两条路径共享 `parse_response()`？

两条路径最终都拿到同样形状的完整响应。共享解析器能让批次顺序、重复 `call_id`、参数形状与支持的
输出类型采用同一套规则。流式 Adapter 额外负责验证事件顺序和最终文本一致性。

### 6. 自动重试已经发布过部分文本的请求有什么问题？

重试通常开启一轮新生成，文本可能重复或发生变化，新调用也可能产生新的响应 ID 和 `call_id`。
直接把新片段拼到旧文本后会混淆两轮，直接沿用旧调用关联也可能把结果回传到错误的调用上。
如果上层决定重试，应把新尝试与旧尝试分别记录，并让 Host 明确如何显示旧片段。本课在流错误处结束。
