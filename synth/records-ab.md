# OpenCode 与直连 API 的配对小样本

从项目根目录运行。入口只包含三组离线数据题，每组调用两条管线。它不读取生产批次计划，不更新注册库的抽样次数，也不会继续之前暂停的批次。

| 编号 | 数据 | 共同要求 |
|---|---|---|
| 950001 | Unicode Blocks 15.1.0 | 复核字体覆盖范围，更正分区汇总 |
| 950002 | Chinook SQLite | 核对唱片店销售报表，交付月结差异 |
| 950003 | CPython TOML 样例 | 核对配置迁移前后的字段类型、层级 |

配对单位是同一份命题任务。两边独立生成题包，最终题面、解法、评审反馈和尝试次数都可能不同。报告核对两边样本清单和初始出题指令的摘要。不把六份成品当作六个独立输入。

## 执行

以下检查不消耗模型额度。预检会校验本地环境资产和 OpenCode 版本，单元测试中的 CLI 只访问本地模拟提供商。

```bash
.venv/bin/python -B -m scripts.records_ab
.venv/bin/python -B -m unittest tests.test_records_ab -v
```

实际运行需要可用的环境池、现有沙箱、单行 Go 密钥文件 `.state/opencode-test.key` 和 OpenCode CLI。命令会产生模型调用，最多同时执行六个任务。使用 `--opencode /absolute/path/to/opencode` 可以显式选择 CLI 二进制文件。

```bash
.venv/bin/python -B -m scripts.records_ab --run
```

命令第一行给出新的运行目录。每个任务使用相同的输出上限、100 次出题步数、5 次修复、3 轮演化、试解和盲解各 20 步。每次发请求前检查该任务已返回的标价，累计达到 $0.40 或运行一小时后停止发起新推理请求。正在进行的请求仍能使最终费用或耗时超过该阈值。

两边复用 `synth_env.run_job`、四角色协议、原沙箱和 stdio-v2 验收。直连端维护消息数组。OpenCode 端每个角色的每次独立尝试分配临时 HOME 与会话 ID，使用 `opencode run --standalone --session` 续接，只提供本轮反馈。临时目录随任务结束清除。CLI 加载角色指令与自身系统提示，原生宿主工具被禁用。CLI 与直连使用相同的 Go 请求客户端，每个会话有自己的 `x-opencode-session`。本地适配器将同一个非流式上游的回复转为 CLI 所需的事件流，OpenCode 子进程只拿到该轮回环服务的临时凭证。CLI 每轮进程启动时间计入总耗时。

该对比检验以上会话管理方式在这三组输入下的表现，无法代表开放原生工具的交互式开发体验。

## 离线核账

将下面的目录参数替换为本次运行第一行输出的目录。命令仅读取已完成的六个结果，生成 `comparison.md`、`comparison.json` 和 `pairs.csv`。

```bash
.venv/bin/python -B -m scripts.records_report synth/records-ab-20261225T171924Z
```

每个分组的 `usage.jsonl` 持续记录请求启动和上游账单回执。每条回执分别累计 `list_cost`、`allowance` 和 `cost`。推理 token 已包含在输出中。角色计数、会话和请求号会与 `result.json`、`turns.jsonl` 交叉检查。遇到缺失回执时报告会标明已知金额不完整。

合格要求工程验收通过、选中版本的评审判定为 `accept`、最终盲解通过。每道合格题的单位标价是全组所有尝试的标价总和除以合格题数，额度和工时同理。其他口径独立展示。没有合格题时不计算单位成本。

## 首轮技术中断

本次运行的 Unicode 题首次在 CLI 评审阶段中断。服务端已经给出计费回执，但该轮没有进入外层驱动的累计值。用本地模拟提供商回放时，空正文会触发 CLI 再次请求，原先每轮只接受一个请求的适配器因此返回了错误。修正后，适配器将第一条空回复交回原驱动，由原有规则决定是否重试。该修正已通过真实 CLI 加模拟回复的两轮测试。

首轮脚本快照在运行目录的 `runner.py.txt`。修正后的单例补跑写入独立的 `adapter-retry` 子目录，沿用了扣除首跑消耗后的标价和执行时间预算。报表核对补跑输入，只允许与原技术失败项配对。主表将先前消耗计入同一组总成本，同时保留原始首轮比较和去掉故障开销的结果。

CLI 配置采用 [OpenCode 自定义提供商](https://opencode.ai/docs/providers/#custom) 和 [V2 权限规则](https://opencode.ai/docs/permissions/)。计费字段含义见 [OpenCode 推理接口](https://opencode.ai/docs/console/api/inference)。

## 长对话重测

首轮自定义提供商没有显式声明上下文容量。Chinook 首轮和 Unicode 的第一次补跑在约 10.8 万输入 token 时中断。模拟长对话时可以观察到 CLI 发起额外的摘要请求，被单请求限制拒绝。没有保存故障现场的 CLI 错误正文，无法逐次还原触发原因。依据 [OpenCode 的模型对照页](https://opencode.ai/data/compare/deepseek/deepseek-v4-flash/deepseek/deepseek-v4-1-flash-1214) 将适配器的上下文容量显式设为 100 万，输出上限仍为 32768。三轮本地长对话测试均只发出一次请求。

`context-fix` 保存显式声明上下文容量后的两次重测。这两次重测重新采用和直连相同的单任务预算。计费报告同时展示初次运行、包含所有技术中断的实际开销和排除中断开销的最后一次结果。TOML 没有技术中断，不重测。
