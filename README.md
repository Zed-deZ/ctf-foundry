# CTF Foundry · 契约与运行骨架 v1

本工程独立运行。回归范围包括两道手写开发题、三条手写格式夹具和中性运行时探针。默认正式来源表和探针表为空。三池采集契约与交接包保持冻结。

| 使用者 | 入口 |
|---|---|
| 三池采集方 | [交接说明](contracts/README.md) · [离线预检包](collector-kit-v1.zip) |
| 题包作者 | [第九节目录、生命周期、verifier、终端协议](contracts/PACKAGE.md) |
| 维护方 | [策略格式](contracts/policy.schema.json) · [开发策略样例](tests/fixtures/policy.json) · [开箱验收结果](evidence/run.json) |
| 复核者 | [基础设施实测](evidence/infrastructure.json) · [测试记录](evidence/tests.txt) · [交接班轨迹](evidence/challenge_000001.jsonl) · [展板复原轨迹](evidence/challenge_000002.jsonl) |

## 安装与复验

在本工程根目录执行。首次运行先完成安装。已有可用的 `.venv`、系统依赖和锁定 wheel 缓存时，可直接运行 `make verify`。

```bash
make setup
make tools
make verify
```

- `make setup` 创建或更新独立虚拟环境，安装 [CLI 依赖](requirements.lock)，调用 `make tools`，然后构建或校验只读运行时。
- `make tools` 可独立重跑。它按 [wheel 版本和哈希](config/tool-wheels.lock) 下载或复用 `.runtime/wheels/` 下的二进制和纯 Python wheel。安装阶段需要可用的软件包索引或本地源。工具库只进入沙箱镜像。
- `make verify` 在本机离线执行。它校验 [冻结基线](tests/regression-baseline.json)、交接包及包内各文件，运行全部测试，包含从空目录重建镜像并比对锁文件、检查题包文档示例和参数范围。随后使用临时库完成三个池的开发条目入库、采样、导出与字节核对。旧两题各复建两次，检查正反例，扰动、重置、执行参考解并独立判分。初始和两次重置的摘要都必须等于首轮基线。
- [基础设施证据](evidence/infrastructure.json) 包含实测工具版本、编译程序的权限检查、内核限额与拒绝原因、成对沙箱的命名空间编号、服务只读检查和复位记录。测试在两个独立网络中同时使用同一个端口，宿主只保留一个未监听的测试端口。端口、命名空间编号、尝试 ID 与耗时可以变化。任何探针缺失或回归失败都会令验收失败。
- [闭环报告](evidence/run.json) 和 [测试日志](evidence/tests.txt) 在全部通过后更新。原始尝试保留在这两题各自的 `trajectories/` 下。

实测平台为 Linux x86-64、系统 Python 3.9.5 和 Bubblewrap 0.4.0。需要非特权用户命名空间和嵌套命名空间，宿主可读取自身子进程的 `/proc` 信息。系统依赖包括 `make`、`python3-venv`、`bubblewrap`、静态 BusyBox、Bash、`unshare`、`prlimit`、`libseccomp.so.2`、`ldd`、`dpkg-query`、GCC、binutils、GDB、strace、`libc6-dev`、`linux-libc-dev` 及 GDB 嵌入的 Python 标准库。系统解释器要求在 `/usr/bin/python3`，标准库位于 `/usr/lib/pythonX.Y`。

### 受限工具链

[镜像构建器](foundry/runtime.py) 依据 [工具白名单](foundry/toolchain.py) 复制编译器、C 头文件、链接所需制品、动态库和选定的 Python 模块。依赖解析只对确定的系统二进制执行。[运行时锁](config/runtime.lock.json) 固定工具二进制、wheel 锁文件和整棵镜像树的 SHA-256。每次创建沙箱对象都复核镜像，校验失败时停止。宿主系统版本或库内容变化可能导致重建摘要变化。维护方可用 `.venv/bin/python -m scripts.runtime_candidate` 输出候选清单，独立核对后再决定是否更新锁。命令本身不会改写锁。

| 能力 | 范围 |
|---|---|
| C 编译与文件检查 | GCC 9.4、binutils 2.34 的 `as`、`ld`、`readelf`、`objdump`、`nm` 等。回归直接在沙箱编译、运行并读取 ELF 头 |
| 调试与跟踪 | GDB 9.2、strace 5.5。仅选手终端允许跟踪自己启动并请求跟踪的子进程，拒绝 `PTRACE_ATTACH` 和 `PTRACE_SEIZE`。构建、服务和判分保持禁用跟踪。沙箱无 `/proc`，部分 PIE 符号断点和依赖进程文件系统的功能受限 |
| Python | `python3 -IB` 可用 pyelftools、Capstone 和受限的 pwntools 4.14.1 模块，包括 `pwnlib.util.packing` 与缓冲套接字接口。无全量 `pwn` 入口。带 `-S` 的解释器不加载第三方包 |

### 题包运行选项

[题包元数据](contracts/metadata.schema.json) 的 `schema_version` 仍为 1，新增可选的 `runtime` 和 `service`。旧包无需迁移。默认单步墙钟 10 秒、每进程虚拟地址空间 256 MiB、单文件 16 MiB、单次快照合计 16 MiB。需要服务时，主控在每次重置时创建仅含 `lo` 的新网络。服务与选手在其中通过 `localhost` 通信，使用不同的文件副本、进程空间和临时目录。只有显式启用私有文件的服务能看到只读 `/flag`。具体字段、就绪协议及适用阶段见[题包契约](contracts/PACKAGE.md)。

```bash
make test
.venv/bin/python -m foundry verify tests/packages/challenge_000001
.venv/bin/python -m foundry verify tests/packages/challenge_000002
.venv/bin/python -m foundry play tests/packages/challenge_000001
```

最后一条命令读取 JSONL。按行输入 `{"command":"ls /case"}`、`{"reset":true}` 或 `{"submit":{"schema_version":1,"answer":0}}`。交给采集方时分发已冻结的 [collector-kit-v1.zip](collector-kit-v1.zip)。安装和验收都不会重新打包。

## env-v1 自适应命题

新批次默认采用四角色方案。Author 出题，工程验收后 Trial Solver 试解，Reviewer 独立评审，题包冻结后 Final Solver 正式盲解。四个角色共用 `--model` 指定的同一模型，各自使用独立会话和环境副本。以下命令使用已配置的本地三池和模型接口，会产生模型调用费用。

```bash
.venv/bin/python scripts/synth_env.py --categories misc --per-category 1
```

| 参数 | 新批次默认值 | 作用 |
|---|---:|---|
| `--max-evolutions` | 3 | Reviewer 判定 EVOLVE 后最多再改几轮，可选 0 到 3。设为 0 沿用原线性流程（无试解和评审，默认也关闭盲解） |
| `--max-steps` | 100 | 单题出题会话（Author）总调用上限，含探索、交付和修复 |
| `--max-repairs` | 5 | 工程验收失败与 Reviewer 判定 REPAIR 共享的修复上限，独立于演化轮数 |
| `--blind-steps` | 20 | Trial Solver 和 Final Solver 各自的调用上限。自适应流程必须至少为 1 |

**Author**　沿用 RUN/FILE 协议，通过 FILE 分批提交 14 个必填槽位；凑齐后驱动自动装配、占位符展开与预检。工程验收失败计入修复次数并把脱敏错误回给出题模型；重复提交与已评审版本完全相同的设计不消耗修复或演化次数。

**Trial Solver**　每个通过工程验收的候选题包都会在新的 `Attempt` 中独立试解。试解者与正式答题者拥有相同的公开题面、终端、提交权限和调用预算。它看不到出题记录、参考解、生成器或判分器。驱动将试解结果和脱敏的轨迹摘要交给 Reviewer。

**Reviewer**　评审另开会话，在相同初始快照的独立副本上核对试解证据。评审材料包含公开题面、环境信息、试解记录、参考解、生成器和 `tests/verify.py` 的脱敏源码，不提供作者历史、私有参数、答案或控制用例。评审可在自己的公开终端执行最多 6 条核对命令，不能提交答案或修改候选包。评审按 [env_review.txt](prompts/env_review.txt) 的六项检查输出 `accept`、`evolve`、`repair` 或 `recheck` 及具体依据。连续 3 次无效则本题失败。每次复核都重新启动试解和评审会话。

**演化与修复**　初稿记为第 0 轮。[演化状态机](scripts/evolution.py) 区分修复级缺陷（`discoverable`、`sound`）与演化级缺陷（`grounded`、`no_recipe`、`no_shortcut`、`dependency`）。`repair` 修复当前候选、不消耗演化轮次；`evolve` 把反馈回给出题模型并开启下一轮，最多三轮；`recheck` 仅在盲解未通过且六项检查全部为真时可用于再复核一次（`MAX_RECHECKS=1`），复核后按缺陷优先级收敛为 repair、evolve 或 accept。候选按修复级缺陷数、演化级缺陷数、总缺陷数排序，平局保留较早版本；达到轮数上限或 `accept` 后，仅在最佳候选无修复级缺陷时冻结到本次运行目录的 `<题号>` 子目录。盲解未通过不会自动判为合格，评审失败、额度耗尽或修复超限都不会冻结题包。

| 停止原因 | 处理方式 |
|---|---|
| `accepted` | Reviewer 判定 ACCEPT，候选通过全部六项检查并冻结 |
| `limit` | 达到演化轮数上限，选用缺陷最少的可用候选冻结 |
| `unusable` | 无可用候选、修复超限或评审失败，停止构建且不冻结 |

**Final Solver**　题包冻结后，驱动重建并比对快照，再在新的 `Attempt` 中只给正式 Solver 公开题面和终端。最终盲解与试解和评审隔离，避免评审参与迭代带来的选择偏差；一次提交即结束，结果不回传给出题模型。工程验收看 `status`，最终评测看 `blind.status`；最终盲解被拒或超时不会改写已通过的工程验收。盲解未通过可能源于任务歧义、模型能力或调用预算，不能单独证明题目难度。

**角色记录**　`logs/<题号>.json` 保存出题步骤、各版本试解和评审记录。题包内的 `trajectories/` 用 `trial_solver`、`reviewer`、`solver` 分别标记试解、评审和最终盲解。`reference` 仍是工程验收的参考解。每题的 `tokens`、`trial_solver_tokens`、`reviewer_tokens`、`blind.tokens` 分别统计四个角色的用量。`summary.json` 按角色汇总。历史三角色记录的 `reviewer_tokens` 已包含试解用量，保持原值。

**续跑**　续跑同一批次时沿用原命令和 `--out`，方案参数由 `plan.json` 恢复，旧计划缺少字段时按线性流程 `(0, 0)` 继续；显式参数与计划冲突会拒绝启动。更换方案请用新目录。

加上 `--retry-failed` 会重试出题失败的任务。已冻结的题包仅在最终盲解遇到 `error` 或 `quota_exhausted` 时单独重试盲解，保留原题包与 Author 日志，历史评估保存在 `blind_history` 中，汇总用量包含重试。提交错误（`rejected`）、用尽步数（`budget`）和主动跳过（`skipped`）均保留首次结果。

## 入库和调度

```bash
db="$(mktemp -d)/dev.sqlite"
for file in tests/fixtures/*/entry.json; do
  .venv/bin/python -m foundry check "$file"
  .venv/bin/python -m foundry --db "$db" ingest "$file" --policy tests/fixtures/policy.json
done
.venv/bin/python -m foundry --db "$db" sample --split dev --seed demo
.venv/bin/python -m foundry --db "$db" assets --split dev dev-meter "${db%/*}/export"
```

- **信任边界**　只有维护方操作 CLI，保管策略、数据库、运行时、题包和轨迹。采集方只提交目录。将交付件移入维护方独占的稳定暂存目录再校验。选手只能连接 `play` 的输入输出流。不要将宿主账号、CLI 选项、配置路径或数据库权限授予采集者和选手。
- **来源分区**　默认使用 [config/policy.json](config/policy.json) 和 `.state/registry.sqlite`。维护方为每个 `source.group` 指定唯一分区和大小写精确的 URI 前缀，HTTPS 前缀以 `/` 结束，URN 前缀以 `:` 结束。重叠的跨分区前缀会被拒绝。全量正式数据共用一个注册表才能执行跨池、跨分区查重。测试命令始终显式使用临时库。
- **环境授权**　先用 `check` 得到输入摘要。维护方独立复核固定版本、来源、文件和配方，再在 `probes[条目ID]` 设置版本、输入摘要、目标制品路径及其已知 SHA-256、运行标准输出、只读验证 argv 和预期标准输出。严格按字节比较，包含换行。应使用独立于待测软件的可信探针，避免仅核对程序的自报信息。开发样例实际生成源码、编译字节码、运行，再由独立探针读取结果文件复算。不要采用采集者提供的策略。
- **环境实测**　构建、运行、探针分别在全新沙箱中强制执行。任一步失败均无入库记录。通过后原始输入与 [验证回执](contracts/receipt.schema.json) 分开存储。调度返回 [带回执的环境记录](contracts/registered-environment.schema.json)。回执绑定输入、可信探针、运行时、构建快照、运行及验证输出。环境输入摘要覆盖 `kind`、`software`、以路径为键的文件摘要映射 `assets`、`recipe` 的规范 JSON，编码为 UTF-8，键排序，无额外空白。
- **去重和泄漏**　正式写入前在 SQLite 写事务内重查全局 ID、规范化来源、内容、来源组及环境文件摘要。忽略来源查询串、锚点及尾斜杠。示例题面、种子标题和摘要分别经过 NFKC、大小写、标点、空白、数字归一化比对。环境按文件哈希集合查重，单文件禁止跨分区复用。可疑 flag、题解标识、常见转义和可读 Base64 内容会触发硬拒绝。文本启发式会有误报和漏报，无法判断任意改写、压缩内容或隐写。真实来源与泄漏仍需抽检。
- **调度**　[sampling.json](config/sampling.json) 指定三个池各自的数量和可选方向标签。空列表接受任意标签，有值时每个条目至少匹配其中一个标签。分区必须显式指定，缺少资源则整次回滚。优先选使用次数少的条目，用种子和条目 ID 打破平局，同一数据库状态与种子可重放。方向词表和比例由输入与调度配置决定。资产由 `assets` 按同一分区导出到全新目录。
- **提示词**　[generator.txt](prompts/generator.txt) 接收 `$context`，[solver.txt](prompts/solver.txt) 只接收 `$instruction`。`sample` 与 `play` 都支持由维护方传入 `--prompt 文件路径`。采用 Python `string.Template`，字面美元符写为 `$$`。模板渲染不触发模型调用。

## 隔离与适用范围

[沙箱](foundry/sandbox.py) 使用独立的用户、挂载、PID、网络、IPC、UTS 和 cgroup 命名空间，清空宿主环境，丢弃能力，并采用 [seccomp](foundry/filter.py) 默认拒绝的系统调用白名单。运行时只读，选手可写自己的 `/case` 和临时空间。宿主根目录、项目、进程文件系统和外部服务套接字不挂入沙箱。[回环监督进程](foundry/pair.py) 先验证网络已经脱离宿主且只有 `lo`，才启动各自隔离的服务端和选手端。二者只共享本次尝试的网络。无宿主监听、端口转发和外网路由。判分始终使用新的独立沙箱。隔离不可用时直接失败。

本实现共享宿主内核。现有探针覆盖已列举的权限和隔离边界，无法证明不存在任意内核或工具漏洞。限额按单进程、文件和快照执行，未提供整组内存或磁盘硬配额、虚拟机级隔离或生产多租户防护。终端为命令流接口，暂不支持全屏 PTY。
