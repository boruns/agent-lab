# Agent Lab 文档中心

这是项目文档的唯一入口。课程按照能力依赖组织，不需要一次读完所有文档；完成当前课并通过
审阅后，再进入下一课。

## 当前学习位置

| 项目 | 内容 |
| --- | --- |
| 当前阶段 | 阶段 3：模型 Provider |
| 当前课程 | [第 15 课：运行状态与完整轨迹](03-providers/15-run-trace.md) |
| 最近完成 | [第 14 课：流式响应、取消、部分输出和连接中断](03-providers/14-streaming-responses.md) |
| 已完成 | 第 1～14 课，涵盖 ReAct、可靠工具系统、模型 Provider、工具调用与同步流式响应 |
| 下一课 | 第 16 课：模型、工具、Token、金额和时间预算 |
| 后续实战 | [Agent、MCP Server 与 Skill 教程安排](00-overview/curriculum.md#11-后续动手教程) |

运行当前验收：

```bash
uv run pytest --ignore=tests/test_run_trace.py
uv run pytest tests/test_run_trace.py
uv run ruff check .
uv run ruff format --check .
```

第 15 课的用例预期停在待实现的轨迹入口。完成练习后用 `uv run pytest` 运行全量测试。

## 从哪里开始

1. 先读[系统课程总纲](00-overview/curriculum.md)，了解整体目标和当前阶段；
2. 查看[项目流程图](00-overview/project-flow.md)，理解当前代码已经形成的完整链路；
3. 回顾[第 14 课思考题答案](03-providers/14-streaming-responses.md#18-思考题参考答案)，确认如何区分成功、取消和中断；
4. 跟着[第 15 课计算助手练习](03-providers/15-run-trace.md#2-先运行一个离线计算助手)运行现有 Agent，再补上结构化轨迹；
5. 开始第 16 课前，先验收第 15 课并回顾思考题。

## 目录结构

```text
docs/
├── README.md
├── 00-overview/                  # 全局约定与课程地图
│   ├── curriculum.md             # 唯一的完整课程顺序
│   ├── project-flow.md           # 当前实现的端到端流程图
│   ├── course-method.md          # 学习方法与工程原则
│   ├── python-environment.md     # uv 与 Python 环境
│   ├── model-providers.md        # DeepSeek 优先的 Provider 策略
│   └── desktop-ui.md             # Tauri + Vue Desktop 技术路线
├── 01-foundations/               # Agent 基础
│   └── 01-minimal-react-agent.md
├── 02-tools/                     # 工具与执行边界
│   ├── 02-safe-tool-execution.md
│   ├── 03-json-schema.md
│   ├── 04-argument-validation.md
│   ├── 05-tool-results.md
│   ├── 06-retries-timeouts-cancellation.md
│   ├── 07-side-effects-and-permissions.md
│   └── 08-tool-registry.md
└── 03-providers/                 # 模型协议与 Provider 适配
    ├── 09-llm-foundations.md
    ├── 10-provider-adapter.md
    ├── 11-deepseek-transport.md
    ├── 12-function-calling.md
    ├── 13-parallel-tool-calls.md
    ├── 14-streaming-responses.md
    └── 15-run-trace.md
```

未来阶段只在真正开始时创建目录，避免出现大量空目录。

## 全局文档

- [系统课程总纲](00-overview/curriculum.md)：阶段依赖、完整课序、验收项目和语言选择；
- [项目流程图](00-overview/project-flow.md)：当前已实现能力的端到端运行链路与边界；
- [学习方法与工程原则](00-overview/course-method.md)：每课如何学习以及为什么暂不复制 Shannon；
- [Python 环境管理](00-overview/python-environment.md)：uv、依赖、锁文件和常用命令；
- [模型 Provider 约定](00-overview/model-providers.md)：DeepSeek 默认、OpenAI 备用和密钥管理。
- [Desktop UI 技术路线](00-overview/desktop-ui.md)：Tauri/Wails 评估、控制面边界和课程安排。

## 已有课程

### 阶段 1：Agent 基础

- [第 1 课：Agent 的本质与最小 ReAct 循环](01-foundations/01-minimal-react-agent.md) — 已完成

### 阶段 2：可靠工具系统

- [第 2 课：工具契约与安全执行](02-tools/02-safe-tool-execution.md) — 已完成
- [第 3 课：用 JSON Schema 描述工具参数](02-tools/03-json-schema.md) — 已完成
- [第 4 课：执行前校验工具参数](02-tools/04-argument-validation.md) — 已完成
- [第 5 课：结构化 ToolResult 与工具错误分类](02-tools/05-tool-results.md) — 已完成
- [第 6 课：可重试错误、退避、超时与取消](02-tools/06-retries-timeouts-cancellation.md) — 已完成
- [第 7 课：副作用、幂等键、确认与权限分级](02-tools/07-side-effects-and-permissions.md) — 已完成
- [第 8 课：Tool Registry、命名空间与生命周期](02-tools/08-tool-registry.md) — 已完成

### 阶段 3：模型 Provider

- [第 9 课：LLM 基本词汇与 Provider 边界](03-providers/09-llm-foundations.md) — 已完成
- [第 10 课：Provider Adapter 与协议映射](03-providers/10-provider-adapter.md) — 已完成
- [第 11 课：DeepSeek 基础调用与 Transport 边界](03-providers/11-deepseek-transport.md) — 已完成
- [第 12 课：Function Calling 与调用关联](03-providers/12-function-calling.md) — 已完成
- [第 13 课：多个工具调用的顺序与并行策略](03-providers/13-parallel-tool-calls.md) — 已完成
- [第 14 课：流式响应、取消、部分输出和连接中断](03-providers/14-streaming-responses.md) — 已完成
- [第 15 课：运行状态与完整轨迹](03-providers/15-run-trace.md) — 进行中

## 文档约定

- `00-overview/` 只放全项目级约定，不放具体课程；
- 阶段目录使用两位数字，课程文件名保留课号；
- 每篇课程包含问题、作用、实现、验证、思考题；
- 系统总纲维护完整课序；根目录 `README.md` 与本页同步维护当前课程摘要；
- 项目流程图维护当前已实现的完整运行链路；每次课程完成验收后必须同步更新；
- 每次开始或验收一课时，同步检查根 `README.md`、本页、系统总纲中的状态与导航，以及相邻课程的上一课/下一课链接；
- 开始下一课时，先将上一课所有思考题的参考答案补充到上一课文档；进行中的课程不提前公开答案；
- 代码路径相对仓库根目录书写，文档链接使用相对路径；
- 新概念首次出现时使用中文解释，并保留常见英文术语方便检索。
- 协议字段必须明确写出字段名、固定值和类型；多个字段使用表格或完整示例，不使用斜杠简写。
