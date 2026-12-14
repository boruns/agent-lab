# Agent Lab 项目流程图

> **文档类型**：当前实现的端到端运行视图
> **已验收范围**：第 1～15 课
> **最后核验日期**：2026-12-14
> **导航**：[文档中心](../README.md) · [课程总纲](curriculum.md) · [最近验收](../03-providers/15-run-trace.md#7-验证命令与完成标准)

## 1. 如何阅读这份图

这份文档只描述仓库当前实际存在的代码路径，不展示尚未开始的未来架构：

- “已实现”节点已经通过当前课程及此前课程的离线测试；
- 完整的未来课序以[系统课程总纲](curriculum.md)为准；
- 每次课程完成验收后，先更新这里，再开始下一课。

第 15 课通过离线验收。主图展示既有模型与工具循环，第 2.1 节展示 Agent 如何在同一条路径上收集并交付
终止快照。[第 15 课客服实例](../03-providers/15-run-trace.md#2-运行客服-agent-的席位计算)

当前代码中各层职责：

| 层 | 当前职责 |
| --- | --- |
| 模型 | 根据消息与工具定义生成文本和工具调用提议 |
| Agent/Harness | 选择 `decide` 或 `decide_stream`，控制循环、权限、确认、工具执行和最终历史 |
| Adapter | 组装请求、校验流式事件并发布文本增量，用完整响应解析项目 `Decision` |
| Transport | 持有 SDK Client，管理 HTTP 超时和流的关闭，归一化 SDK 对象并记录用量 |
| Host | 可通过 `on_text_delta` 显示文本进度，通过 `on_run_trace` 接收终止快照，通过 `CancellationToken` 请求取消 |
| Tool Registry | 拥有工具公开名称、Schema Validator、解析和生命周期 |
| 工具 | 执行一个经过 Harness 允许的动作并返回 `ToolResult` |
| 外部环境 | DeepSeek API、文件、网络服务或其他真正被工具影响的系统 |

## 2. 全项目端到端主流程

```mermaid
flowchart TD
    USER[用户问题] --> RUN[Agent.run]
    RUN --> INIT[创建 user Message 历史]
    INIT --> STOP{取消、总超时<br/>或最大步数已触发?}
    STOP -- 是 --> CONTROL_ERROR[终止并抛出控制错误]
    STOP -- 否 --> MODE{是否传入 on_text_delta?}
    MODE -- 否 --> MODEL[Model.decide<br/>传入历史和 ToolDefinition]
    MODE -- 是 --> STREAM_DISPATCH[_decide_streaming<br/>检查 StreamingModel 能力]
    STREAM_DISPATCH --> STREAM[StreamingModel.decide_stream<br/>传入历史、ToolDefinition、回调和取消信号]
    STREAM_DISPATCH -. 模型不支持流式 .-> CAPABILITY_ERROR[TypeError]
    STREAM -. 流取消 .-> CONTROL_ERROR
    STREAM -. 其他流错误 .-> STREAM_ERROR[原样传播 ModelStreamError]

    MODEL --> AFTER_MODEL{返回 Decision 后<br/>是否已取消或超时?}
    STREAM --> AFTER_MODEL
    AFTER_MODEL -- 是 --> CONTROL_ERROR
    AFTER_MODEL -- 否 --> DECISION{项目 Decision}

    DECISION -- FinalAnswer --> FINAL_HISTORY[追加 assistant Message]
    FINAL_HISTORY --> RESULT[返回 RunResult]

    DECISION -- 单个 ToolCall<br/>已实现 --> SINGLE[单工具安全执行管线]
    SINGLE --> TOOL_HISTORY{call_id 是否存在?}
    TOOL_HISTORY -- 否：旧课程兼容 --> LEGACY[追加一条 tool Message]
    TOOL_HISTORY -- 是 --> LINKED[追加 assistant Function Call<br/>再追加同 call_id 的 tool 结果]
    LEGACY --> STOP
    LINKED --> STOP

    DECISION -- ToolCallBatch<br/>已实现 --> BATCH_PREFLIGHT[整批 preflight<br/>ID、Registry、权限、参数、确认]
    BATCH_PREFLIGHT --> BATCH_POLICY{显式开启并发<br/>且整批均为 READ?}
    BATCH_POLICY -- 否 --> BATCH_SEQUENCE[按 Provider 顺序执行]
    BATCH_POLICY -- 是 --> BATCH_PARALLEL[有界 ThreadPoolExecutor 并发]
    BATCH_SEQUENCE --> BATCH_MERGE[按原始调用顺序稳定归并]
    BATCH_PARALLEL --> BATCH_MERGE
    BATCH_MERGE --> BATCH_HISTORY[先追加全部 assistant 调用<br/>再追加全部 tool 结果]
    BATCH_HISTORY --> STOP

```

主循环中的关键回路是：

```text
模型决策 → Agent 执行工具 → 写入历史 → 再次请求模型
```

模型只提出动作，Agent/Harness 才拥有执行权。工具结果无论成功还是预期失败，都会作为下一轮模型
输入的一部分；最终回答出现后循环结束。

### 2.1 可选的运行轨迹

```mermaid
flowchart TD
    RUN[Agent.run] --> VALID{timeout 为负数?}
    VALID -- 是 --> INPUT_ERROR[抛出 ValueError]
    VALID -- 否 --> PREPARE[传入 on_run_trace 时创建事件列表]
    PREPARE --> CORE[Agent._run 执行模型与工具循环]
    CORE --> OUTCOME{_run 返回结果或抛出普通异常}
    OUTCOME -- 传入回调 --> SNAPSHOT[将已记录事件组成 RunTrace]
    OUTCOME -- 省略回调 --> FINISH[返回 RunResult 或传播原异常]
    SNAPSHOT --> CALLBACK[调用一次 on_run_trace]
    CALLBACK --> FINISH
    CALLBACK -. 核心运行成功且回调抛出异常 .-> CALLBACK_ERROR[传播回调异常]
```

Agent 在模型派发结束时记录轮次和工具提议，在工具结果写入历史后记录结果。并行批次沿用主线程的
历史归并顺序。Transport 验证的用量随所属模型轮次进入快照，解析失败时也保留已收到的记录。核心运行和
回调都抛出普通异常时，Agent 保留核心运行的原异常。

## 3. Provider 与 Transport 边界

### 3.1 非流式响应

```mermaid
flowchart LR
    HISTORY[项目 Message 历史] --> REQUEST[DeepSeekResponsesAdapter.build_request]
    TOOLS[ToolDefinition 列表] --> CODEC[ProviderToolNameCodec.encode]
    CODEC --> REQUEST

    REQUEST --> PAYLOAD[普通 JSON 兼容 Mapping]
    PAYLOAD --> TRANSPORT[DeepSeekResponsesTransport.create_response]
    TRANSPORT --> CLIENT[OpenAI SDK Client<br/>timeout 明确设置<br/>max_retries 固定为 0]
    CLIENT --> API[DeepSeek Responses API]

    API --> SDK_OBJECT[SDK Response 对象]
    SDK_OBJECT --> DUMP[model_dump mode=json]
    DUMP --> VALIDATE[验证 id、model 与 usage]
    VALIDATE --> RECORD[按需记录当前轮用量和调用 record_call]
    RECORD --> RESPONSE[普通响应 Mapping]
    RESPONSE --> PARSE[DeepSeekResponsesAdapter.parse_response]

    PARSE --> ANSWER[FinalAnswer]
    PARSE --> CALL[ToolCall<br/>带原始 call_id]
    PARSE --> BATCH[ToolCallBatch<br/>完整保序并拒绝重复 call_id]

    CLIENT -. 已知 SDK 或 HTTP 异常 .-> TRANSPORT_ERROR[稳定的 ProviderTransportError 分类]
    VALIDATE -. 响应结构错误 .-> PROTOCOL_ERROR[不可重试的 PROTOCOL 错误]
    REQUEST -. 名称或历史不合法 .-> MAP_ERROR[ProviderMappingError]
    PARSE -. 响应结构不受支持 .-> RESPONSE_ERROR[UnsupportedProviderResponseError]
```

SDK 类型只存在于 Transport 边界。Adapter、Agent、Registry 和工具只能看到项目自有类型或普通
JSON 兼容数据，因此 Provider SDK 升级不会直接污染核心协议。

第 12 课支持单个 Function Call 的双向映射；第 13 课已经把多个调用完整解析为
`ToolCallBatch`，执行整批 preflight，并在默认顺序或显式只读并发后稳定重放调用块与结果块。

### 3.2 同步流式响应

```mermaid
flowchart TD
    START[DeepSeekResponsesAdapter.decide_stream] --> SETUP[检查流式 Transport 和取消信号<br/>build_request 后将 stream 设为 true]
    SETUP --> OPEN[stream_response<br/>从 OpenAI SDK 打开 DeepSeek SSE 流]
    OPEN --> READ[每次读取前后检查取消<br/>Transport 将 SDK 事件转为 Mapping]
    READ --> EVENT{Adapter 校验 type 和序号后<br/>识别事件类型}

    EVENT -- 非空文本 delta --> CALLBACK[缓存片段并调用 on_text_delta]
    CALLBACK --> READ
    EVENT -- 空文本或允许的生命周期事件 --> READ
    EVENT -- response.completed --> PARSE[复用 parse_response<br/>核对最终文本与所发片段]
    PARSE --> RELEASE[关闭 ProviderEventStream<br/>Transport 的 finally 关闭 SDK Stream]
    RELEASE --> DECISION[把完整 Decision 返回 Agent]

    SETUP -. 取消或能力检查失败 .-> EARLY_EXIT[ModelStreamError 或 TypeError]
    SETUP -. 请求映射失败 .-> MAP_ERROR[ProviderMappingError]
    OPEN -. SDK 创建错误 .-> ABORT[退出并关闭已打开的流]
    READ -. 取消、EOF 或读取错误 .-> ABORT
    EVENT -. 序号或类型不合法 .-> ABORT
    EVENT -. response.incomplete 或 response.failed .-> ABORT
    PARSE -. 完整响应不合法或文本不一致 .-> ABORT
    CALLBACK -. Host 回调抛异常 .-> ABORT
    ABORT --> ERROR[流错误携带 partial_text<br/>Host 回调异常原样传播]
```

Transport 在向 Adapter 交付 `response.completed` 事件前校验并记录用量。Adapter 用终止响应解析
`FinalAnswer`、`ToolCall` 或 `ToolCallBatch`。工具参数增量随生命周期事件通过序号检查，真正的
参数来自终止响应。Agent 收到完整调用后才进入工具执行管线，再把结果带入下一轮模型请求。

收到取消信号后，Adapter 保留已发布文本并退出，Agent 将流取消转换为 `AgentCancelledError`。
阻塞中的同步读取在返回或触发 SDK 超时后交还控制权。验证范围包括第 14 课离线测试及此前课程回归，
详见[第 14 课验收记录](../03-providers/14-streaming-responses.md#16-验收记录)。

## 4. 单工具安全执行管线

```mermaid
flowchart TD
    CALL[ToolCall] --> RESOLVE[Tool Registry.resolve]
    RESOLVE --> EXISTS{公开工具名存在?}
    EXISTS -- 否 --> UNKNOWN[UnknownToolError]
    EXISTS -- 是 --> PERMISSION{工具权限已授权?}
    PERMISSION -- 否 --> DENIED[ToolPermissionDeniedError]
    PERMISSION -- 是 --> SCHEMA[Registry Validator<br/>校验 arguments]

    SCHEMA -- 参数无效 --> INVALID[ToolResult.failure<br/>kind = invalid_arguments]
    SCHEMA -- 参数有效 --> EFFECT{permission 值是否为 write?}

    EFFECT -- 否：read --> EXECUTE[_run_tool_with_retries]
    EFFECT -- 是：write --> HANDLER{存在 confirmation_handler?}
    HANDLER -- 否 --> REQUIRED[ToolConfirmationRequiredError]
    HANDLER -- 是 --> CONFIRM[生成幂等键并请求确认]
    CONFIRM -- 拒绝 --> REJECTED[ToolConfirmationRejectedError]
    CONFIRM -- 同意 --> EXECUTE

    EXECUTE --> ATTEMPT[创建 ToolExecutionContext<br/>attempt 与可选 idempotency_key]
    ATTEMPT --> TOOL[Tool.run]
    TOOL --> OUTCOME{ToolResult}
    OUTCOME -- 成功 --> SUCCESS[保存 output]
    OUTCOME -- 不可重试错误 --> EXPECTED_ERROR[保存结构化错误]
    OUTCOME -- 可重试错误 --> RETRY{仍有次数、时间<br/>且副作用允许重试?}
    RETRY -- 是 --> BACKOFF[有界指数退避]
    BACKOFF --> ATTEMPT
    RETRY -- 否 --> EXPECTED_ERROR

    INVALID --> FORMAT[_format_tool_result]
    SUCCESS --> FORMAT
    EXPECTED_ERROR --> FORMAT
    FORMAT --> HISTORY[写入下一轮模型历史]

    ATTEMPT -. 取消或截止时间到达 .-> STOPPED[AgentCancelledError<br/>或 AgentTimeoutError]
```

参数验证失败不会触达工具。对写工具，确认由 Host 控制，模型不能自行批准；重试还必须考虑
幂等性。`ToolResult.failure(...)` 表示可预期的业务或执行失败，工具直接抛出的未知异常仍会终止
当前 Agent run，不会被伪装成正常观察结果。

## 5. 批次工具执行边界

```mermaid
flowchart TD
    BATCH[ToolCallBatch] --> IDS[验证 call_id 非空且批次内唯一]
    IDS --> RESOLVE[解析整批 RegisteredTool]
    RESOLVE --> PERMISSIONS[检查整批 allowed_permissions]
    PERMISSIONS --> VALIDATE[逐项 Schema 校验]
    VALIDATE --> INVALID[参数无效项预置 INVALID_ARGUMENTS]
    VALIDATE --> CONFIRM[合法 WRITE 项逐项确认并生成独立幂等键]

    CONFIRM --> POLICY{parallel_tool_calls 为 true<br/>且所有工具均为 READ?}
    POLICY -- 否 --> SEQUENTIAL[按 Provider 顺序复用重试管线]
    POLICY -- 是 --> PARALLEL[只提交合法项到有界线程池]
    INVALID --> MERGE[保留原始索引]
    SEQUENTIAL --> MERGE
    PARALLEL --> MERGE
    MERGE --> CALLS[按原顺序追加全部 assistant 调用]
    CALLS --> RESULTS[按相同顺序追加全部 tool 结果]

    IDS -. 空或重复 ID .-> FAIL_ID[ValueError]
    RESOLVE -. 未知工具 .-> FAIL_UNKNOWN[UnknownToolError]
    PERMISSIONS -. 未授权 .-> FAIL_PERMISSION[ToolPermissionDeniedError]
    CONFIRM -. 缺少或拒绝确认 .-> FAIL_CONFIRM[确认错误且尚未执行任何工具]
```

批次 preflight 在任何工具运行前完成结构、工具、权限和写操作确认检查。参数错误是单项预期结果，
不会阻止其他合法调用；未知工具、未授权和确认失败是批次级安全边界。并发完成顺序不改变历史
顺序。工具直接抛出的意外异常仍终止 run，Harness 不承诺撤销已经提交的其他调用。

## 6. Tool Registry 的装配与生命周期

```mermaid
flowchart LR
    SOURCES[Tool 或 ToolRegistration] --> REGISTER[ToolRegistry.register]
    REGISTER --> NAME[校验本地名称与可选 namespace]
    NAME --> PUBLIC[生成唯一 public_name]
    PUBLIC --> SCHEMA[Draft 2020-12<br/>检查 JSON Schema]
    SCHEMA --> ENTRY[RegisteredTool<br/>tool + validator + public_name]

    ENTRY --> START[ToolRegistry.start]
    START --> MANAGED{工具实现 ManagedTool?}
    MANAGED -- 是 --> ACQUIRE[按注册顺序 start]
    MANAGED -- 否 --> READY[Registry 状态为 started]
    ACQUIRE --> READY

    READY --> DEFINITIONS[definitions 提供给模型]
    READY --> RESOLVE[resolve 提供给 Agent]

    READY --> CLOSE[ToolRegistry.close]
    CLOSE --> RELEASE[ManagedTool 按逆序 close]
    RELEASE --> CLOSED[Registry 状态为 closed]

    ACQUIRE -. 启动失败 .-> ROLLBACK[逆序关闭已启动工具<br/>并聚合清理错误]
```

Registry 的公开名称和生命周期属于 Host，不属于 Provider。Adapter 只编码或解码公开名称，不查询
Registry；Agent 在真正执行前才解析工具并使用 Registry 已准备好的 Validator。

## 7. 课程完成时如何维护

每次课程通过验收后，按下面顺序更新本文件：

1. 把页首“已验收范围”推进到刚完成的课程；
2. 将该课程对应节点从“脚手架”改为已实现路径；
3. 补充新增的成功分支、错误出口、状态回路和外部边界；
4. 删除已不符合当前代码的旧路径，不保留历史实现快照；
5. 核对类名、方法名、异常名、消息顺序与当前代码一致；
6. 更新“最后核验日期”；
7. 检查本页与两个 README、课程总纲和相邻课程之间的链接。

这份图回答“项目现在怎样运行”；课程总纲回答“项目以后向哪里演进”。两者不能互相替代。
