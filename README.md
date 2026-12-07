# Agent Lab

一个从零实现 AI Agent 的学习型工程。我们以 Shannon 的架构思路为参照，但不依赖
LangChain、LangGraph、CrewAI 等 Agent 框架；每个能力先理解问题和模式，再自己实现。

## 当前进度

| 项目 | 状态 |
| --- | --- |
| 当前阶段 | 阶段 3：模型 Provider |
| 当前课程 | [第 15 课：运行状态与完整轨迹](docs/03-providers/15-run-trace.md) |
| 最近完成 | [第 14 课：流式响应、取消、部分输出和连接中断](docs/03-providers/14-streaming-responses.md) |
| 已完成课程 | 第 1～14 课 |
| 下一课 | 第 16 课：模型、工具、Token、金额和时间预算 |

目前已经完成最小 ReAct 循环、可靠工具系统、Tool Registry、LLM 基础和 Provider Adapter。
DeepSeek 路径支持 Function Call 关联、安全批次执行和同步流式响应。传入 `on_text_delta` 可以
实时接收文本，完整的终止响应通过校验后才会形成回答或工具调用。

## 为什么先用 Python

第一阶段的目标是看清 Agent 的控制循环，而不是处理跨语言通信。Python 的反馈周期短，
模型和数据生态完整，适合先验证抽象。后续在问题真正出现时引入：

- Go：并发编排、任务调度、工作流与多 Agent 协作。
- Rust：工具执行边界、资源限制、沙箱与高可靠运行时。
- Desktop：Tauri v2 + Rust + Vue 3 + TypeScript + Element Plus，作为后期控制面。

语言是解决问题的手段，不是学习目标本身。

## 第 15 课练习

```bash
uv sync
uv run pytest --ignore=tests/test_run_trace.py
uv run pytest tests/test_run_trace.py
uv run ruff check .
uv run ruff format --check .
```

回归命令验证第 1～14 课。第 15 课测试使用离线计算助手和假 Provider 响应，当前预期停在
`Agent.run(on_run_trace=...)` 的 `NotImplementedError`。补齐[第 15 课实现步骤](docs/03-providers/15-run-trace.md#6-实现步骤)后运行全量 `uv run pytest`。

完整课序见[系统课程总纲](docs/00-overview/curriculum.md)。
[后续动手教程](docs/00-overview/curriculum.md#11-后续动手教程)从可离线运行的计算助手 Agent 开始。

## 文档

- [`AGENTS.md`](AGENTS.md)：跨聊天窗口持续生效的项目协作与课程维护约定
- [`docs/README.md`](docs/README.md)：文档中心、当前课程和分类目录
- [`docs/00-overview/curriculum.md`](docs/00-overview/curriculum.md)：系统课程总纲与阶段验收
- [`docs/00-overview/project-flow.md`](docs/00-overview/project-flow.md)：全项目当前实现的端到端流程图
- [`docs/00-overview/desktop-ui.md`](docs/00-overview/desktop-ui.md)：Desktop 技术选型与架构边界
- [`docs/03-providers/10-provider-adapter.md`](docs/03-providers/10-provider-adapter.md)：Provider Adapter 与思考题答案
- [`docs/03-providers/11-deepseek-transport.md`](docs/03-providers/11-deepseek-transport.md)：DeepSeek Transport 与思考题答案
- [`docs/03-providers/12-function-calling.md`](docs/03-providers/12-function-calling.md)：Function Calling 与思考题答案
- [`docs/03-providers/13-parallel-tool-calls.md`](docs/03-providers/13-parallel-tool-calls.md)：第 13 课与思考题答案
- [`docs/03-providers/14-streaming-responses.md`](docs/03-providers/14-streaming-responses.md)：第 14 课实现、代码走读与思考题答案
- [`docs/03-providers/15-run-trace.md`](docs/03-providers/15-run-trace.md)：第 15 课计算助手与运行轨迹练习

## 参考资料

- [《AI Agent 架构：从单体到企业级多智能体》](https://waylandz.com/ai-agent-book/)
- [Shannon](https://github.com/Kocoro-lab/Shannon)
