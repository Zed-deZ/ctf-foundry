# 第九节题包和 verifier v1

完整样例见 [交接班](../tests/packages/challenge_000001) 和 [展板复原](../tests/packages/challenge_000002)。两者仅用于开发。题包由维护方保管，选手仅接收渲染后的公开题面、初始化后的 `/case` 和终端协议。请勿直接向选手分发整个目录。

```text
challenge_000001/
├── instruction.md
├── environment/
│   ├── Dockerfile
│   ├── setup.sh
│   ├── reset.sh
│   ├── private/flag       # 仅在 service.private_flag 为 true 时存在
│   └── assets/
├── generator/
│   ├── generate.py
│   ├── parameters.json
│   └── validate.py
├── solution/
│   ├── solve.sh
│   ├── solve.py           # 可选，作为 solve.sh 的标准输入
│   └── evidence.json
├── tests/
│   ├── verify.py
│   ├── positive/*.json
│   └── negative/*.json
├── metadata.json
└── trajectories/
    └── attempt_<uuid>/events.jsonl
```

## 可选运行配置

[metadata.schema.json](metadata.schema.json) 继续使用 `schema_version: 1` 和 `profile: "offline-v1"`。`runtime` 与 `service` 都是 `metadata.json` 的可选顶层对象，互不依赖。两个对象均拒绝未知字段。旧包完全省略它们时使用原有限额和独立终端，不启动附加服务。三池 entry 与采集方交接格式无变化。

以下 JSON 是两个字段的示意片段，摘要取自[中性健康检查探针](../tests/probes/health.py)。实际配置填入初始化完成后的可执行文件摘要。

```json
{
  "runtime": {
    "timeout_seconds": 4,
    "memory_mib": 128,
    "file_mib": 2,
    "snapshot_mib": 4
  },
  "service": {
    "executable": "health",
    "sha256": "00d2f6f3df810d96388e54daa1e5fad4db9a7a6a38463fa3ee64b907a3f2e78f",
    "port": 23501,
    "private_flag": false
  }
}
```

### runtime

每个字段可单独省略。MiB 等于 1048576 字节，容量字段使用 JSON 整数字面量。上下界均包含端点。

| 字段 | 类型与范围 | 默认值 | 检查位置 |
|---|---|---:|---|
| `timeout_seconds` | 数值 0.1–120 | 10 | 每个构建、验证或判分命令，每条终端命令，以及服务与终端的启动就绪等待 |
| `memory_mib` | 整数 32–2048 | 256 | 每个进程的 `RLIMIT_AS` 软硬上限，限制虚拟地址空间 |
| `file_mib` | 整数 1–128 | 16 | 每个进程的 `RLIMIT_FSIZE` 软硬上限，另检查单个输入和快照文件 |
| `snapshot_mib` | 整数 1–256 | 16 | 读取 `environment/` 和每个阶段的 `/case` 文件快照时，单独计算各树的总字节数 |

服务和选手都继承这些资源上限。服务在命令之间持续运行，单步墙钟不限制本次尝试的总时长。单文件和合计上限分别生效。若需单个文件大于 16 MiB，须同步放宽两项。快照上限在导入和导出时检查，运行中未实施目录容量配额。快照的目录项总数仍限 512。固定限制包括进程 CPU 软硬上限 30/31 秒、`RLIMIT_NPROC=64`、`RLIMIT_NOFILE=128` 和每次交换每路输出 256 KiB。生成程序、参考解和验收器等私有目录继续使用各自原有的 16 MiB 快照限制。

### service 与回环协议

配置 `service` 时四个字段都必填，单次尝试最多启动一个受管服务。

| 字段 | 约束 |
|---|---|
| `executable` | 相对 `/case` 的普通可执行文件路径，须在 `public_files` 中。长度不超过 240，最多 16 层，路径段仅用 ASCII 字母、数字和 `_+.-`。禁止绝对路径、空段、点段和链接 |
| `sha256` | 初始化后文件字节的 SHA-256，以 64 个小写十六进制字符表示。两次构建和每次服务暂存均检查可执行位及摘要 |
| `port` | 十进制整数 1024–65535。服务必须使用 IPv4 TCP，在 `127.0.0.1` 的该端口接受连接。选手可用 `localhost` 或 `127.0.0.1` |
| `private_flag` | 布尔值。为真时须有 `environment/private/flag`，为假或未声明服务时禁止该文件。文件须为 1–4096 字节的普通文件，去除首尾空白后不能为空 |

1. 主控把私有文件从输入中取出，再按 Dockerfile 复制 `assets/`。私有文件不参与公开目录的复制，也不传给构建脚本、生成器、选手或验收器。公开题面与文件不得含有私有值。主控独占临时目录，使用独占创建和 `0400` 权限暂存私有文件，仅在服务端只读挂载为 `/flag`。服务返回什么数据由其自身协议决定，平台不会代为过滤业务响应。
2. [监督进程](../foundry/pair.py) 使用 `unshare -Urn` 新建网络，确认网络命名空间编号与宿主不同、唯一接口为 `lo`，再启用回环并创建两个 Bubblewrap 沙箱。它们共享本次尝试的网络，各自拥有用户、挂载、PID、IPC、UTS 和 cgroup 命名空间。无宿主监听与转发。其他尝试和判分器各自拥有独立网络。
3. 服务以 `/case/<executable> <port>` 形式直接启动，工作目录为 `/case`，唯一参数为端口字符串，标准流连接到空设备。程序须以前台进程持续运行。服务看到初始文件的只读独立副本及私有 `/tmp`。选手修改自己的文件不会改变服务副本。
4. 主控发起一次无业务数据的 TCP 连接，连通后立即关闭。服务必须能接受该空连接并继续监听。就绪后才开放选手终端。启动失败、超时或服务意外退出都会关闭这对沙箱，不会回退到宿主网络。重置会销毁两端并从初始快照重新启动，服务的进程状态和临时文件均不继承。
5. 终态只取选手的 `/case` 文件。判分器无法接入原来的回环服务。需要判定的结果应通过提交对象或选手终态表达。轨迹的 `build.data.limits` 记录有效限额，启用服务后 `reset.data.ready_service` 记录主机、端口、路径与摘要。私有值不会由主控写入这些字段。

### 工具与权限

锁定的运行时只读挂入沙箱，包含 Bash、静态 BusyBox、Python 3、GCC、binutils、GDB 和 strace。选手可通过 `python3 -IB` 导入 pyelftools、Capstone 和 [pwntools 白名单模块](../foundry/toolchain.py)。`python3 -SB` 用于隔离的生成、验证和判分脚本，不加载这些第三方包，并保留 `PYTHONHASHSEED=0` 以保证构建确定性。GDB 和 strace 仅能在选手终端跟踪主动请求跟踪的子进程，禁止附加到已有进程。沙箱不提供 `/proc`，依赖它的动态地址解析和调试功能受限。完整依赖与哈希更新流程见[工程文档](../README.md)。

## 生命周期

1. 依据 [metadata](metadata.schema.json) 校验题目 ID、分区、方向标签、运行配置、精确文件白名单和验收协议。题面为非空 UTF-8 Markdown，最多 64 KiB。私有 [evidence](evidence.schema.json) 记录观察和预期事实。参数为 JSON 对象。
2. `offline-v1` 仅接受以下两行 Dockerfile。执行器将其解析为文件复制规则，在本机预制的隔离运行时中完成初始化。任意 Docker 指令、拉取镜像、访问 Docker 接口均不受支持。

   ```dockerfile
   FROM scratch
   COPY assets/ /case/
   ```

3. 顺序执行 `bash -eu /payload/setup.sh`、`python3 -SB /payload/generate.py`、`bash -eu /payload/reset.sh`。每步使用独立沙箱，工作目录为 `/case`，只读挂入本步脚本。生成步骤另有 `/payload/parameters.json`。跨阶段仅复制普通文件快照，子进程、环境变量和 `/tmp` 随阶段销毁。
4. 初始文件集合须与 `public_files` 完全相同。所有公开路径、内容和题面经过泄漏扫描。随后在只读快照上运行 `python3 -SB /payload/validate.py`，退出码必须为零。独立执行两轮上述构建，文件路径、字节和可执行位必须相同，任一不一致均拒绝启动。
5. 确定性重置直接使用已验证的内存快照，销毁旧终端、临时目录、进程及命名空间，再创建同一初始状态。对实际恢复的文件复算摘要。固定普通文件权限 0644/0755、目录权限 0755、修改时间 946684800。目录由文件路径推导，空目录、所有权、扩展属性和特殊文件不属于状态。禁止链接。运行中的时钟、随机源及进程号不作为重置数据。
6. `solution/solve.sh` 的内容作为一条多行 Bash 命令发给全新公开终端。若存在 `solution/solve.py`，主控使用带引号的 here-document 将其内容传给 `solve.sh` 的标准输入，不挂载解答目录。命令需成功退出且仅输出一个提交对象，诊断请保存在文件中。参考解与独立玩家分属不同尝试。解答结束后关闭该 PID 命名空间，读取终态，再在另一个沙箱内判分。
7. 一次尝试允许多次重置，最多提交一次。提交、断开、异常和超时均进入销毁流程。按 [trajectory](trajectory.schema.json) 逐行记录题目、分区、尝试、角色、序号、相对时间及事件数据。轨迹包含提示词、命令、退出码、合并输出、提交、判分和销毁事件。参考解轨迹含私有内容，禁止提供给选手或混入独立求解轨迹。

## stdio-v1 判分接口

- 主控程序先按 [submission](submission.schema.json) 验证提交，限制编码后不超过 64 KiB，随后把单个 UTF-8 JSON 对象写入标准输入并关闭输入流。
- 启动 `/usr/bin/python3 -SB /payload/verify.py`。该沙箱只读挂入选手终态 `/case` 和私有验收脚本，拥有独立的临时目录和网络。需要的期望事实应放在私有脚本中。不得执行选手文件或从选手目录导入模块。
- 标准输出限一个 [verdict](verdict.schema.json) 对象，最多 4096 字节。通过和拒绝都以 0 退出。`score` 位于 [0,1]，仅满分时 `passed` 为真。`code` 为简短机器标识。选手仅收到 `passed` 和 `score`。崩溃、超时、非法输出、重复键、非有限数值、矛盾结果均作为验收错误处理，无奖励。
- 正反例各至少一个，遵循 [verifier-case](verifier-case.schema.json)。每个测试从独立初始快照出发，`files` 以 UTF-8 文本在快照中创建或替换文件，`submission` 为对应提交。每个正例必须通过，每个负例必须拒绝。主控在 `verify` 和 `play` 时都运行这些控制测试。

一次提交及其判分示例如下。

```json
{"schema_version":1,"answer":{"count":3}}
```

```json
{"schema_version":1,"passed":false,"score":0.5,"code":"partial"}
```

## stdio-v2 判分接口

`metadata.verifier: "stdio-v2"` 用于 `env-v1` 题包，放开答案形态与校验逻辑，同时保留外部 token 锚点、只读判分与控制用例机制。`stdio-v1` 包的行为与上述接口完全不变。

- 约定提交为 `{"schema_version":1,"answer":{"anchor":"<完整令牌>", ...}}`。`answer` 必须是 JSON 对象，固定包含 `anchor` 字段，值为还原出的完整 token 字符串（校验时可 `strip()`）；此外至少包含一项可由公开文件、`/case/_env/**` 或服务交互推导的语义字段，字段名、类型、格式与精度由题面写清。不再强制 `/case/prize.txt`；需要文件产物时在题面写明路径与文本格式，`verify.py` 在只读最终 `/case` 上检查。
- `solution/solve.sh` 结束时只向标准输出打印一行 submission JSON；中间文件放 `/tmp`，stdout/stderr 不得输出该行之外的调试信息或 token。
- `tests/verify.py` 仍从标准输入读取 submission，在只读沙箱运行，通过或拒绝都以 0 退出并只输出一行 [verdict](verdict.schema.json)。必须包含一行 `EXPECTED = "@@TOKEN_SHA256@@"`（驱动替换为真 token 摘要），对 `answer["anchor"]`（可 `strip()`）计算 SHA-256 与 `EXPECTED` 比较；同时按题面规则校验其余字段和/或 `/case` 文本产物，至少一项独立于锚点的语义事实，不得只比锚点。不得执行选手文件、不得写文件、不得读取 `/flag`；任何异常须捕获为拒绝 verdict。
- 三份必填用例（占位符由驱动展开，不再覆写）：`tests/positive/ready.json` 为完整合法 submission 且 `answer.anchor` 写 `@@TOKEN@@`；`tests/negative/wrong-token.json` 的 `answer.anchor` 写 `@@WRONG_TOKEN@@` 且该用例不得再含 `@@TOKEN@@`；`tests/negative/missing.json` 的 `answer.anchor` 写 `@@TOKEN@@`（锚点正确），但至少一个其他必需字段错误/缺失或必需文件缺失，展开后须与所有正例不同。允许另加 `tests/positive/*.json`、`tests/negative/*.json`，总用例数不超过 8；每份正例的 `answer.anchor` 都必须写 `@@TOKEN@@`。装配时若用例顶层缺少 `files` 会补为 `{}`，若 `files` 误写在 `submission` 内会移到顶层；其余结构错误（含具体用例路径与字段）直接拒绝。
- 控制测试由 `Challenge.check_verifier` 执行：所有正例必须通过，所有模型负例必须被拒；此外对每份正例现场派生一份锚点负例（复制该正例，仅把 `answer.anchor` 换成 `flag{toy_wrong_<sha256(anchor)[:16]>}`，不落盘）并要求被拒。返回 `{"positive": P, "negative": N, "derived_negative": P}`（要求 `P >= 1`、`N >= 2`、`derived_negative == P`），`scripts/synth_env.py` 预检与 `scripts/verify.py` 按该结构验收。
- 装配期对全部文件块（含用例 JSON）做字符串占位符替换：`@@TOKEN@@`、`@@TOKEN_SHA256@@`、`@@WRONG_TOKEN@@`、`@@ID@@`、`@@DIRECTION@@`、`@@PORT@@`、`@@EXECUTABLE_SHA256@@`；展开后全包不得残留任何 `@@[A-Z][A-Z0-9_]*@@`。

## 选手终端协议

由主控启动 `play`。标准输出先写一行 `{"prompt":"..."}`，之后每行输入一个操作并读一行响应。下面三行依次执行命令、重置、提交。

```jsonl
{"command":"pwd; ls -A"}
{"reset":true}
{"submit":{"schema_version":1,"answer":0}}
```

命令响应中有 `exit` 和 UTF-8 的 `output`，终端合并 stdout 与 stderr。重置响应有 `reset` 摘要。单次输入行最多 65536 字节。Bash 会话保留工作目录、变量、文件和后台进程。用多行命令、管道或 here-document 提供程序输入。当前是命令流接口，未提供全屏 PTY。退出 shell 或破坏命令分帧会终止该会话。

## Profile env-v1

`profile: "env-v1"` 在保持上述目录与运行语义不变的前提下，把抽样得到的真实环境资产 `_env/**` 原样注入题包，并补齐 `metadata.env` 与 `metadata.provenance`。该配置由出题驱动 `scripts/synth_env.py` 装配、预检并写入；旧 `offline-v1` 包与校验行为不变。

### 槽位与写作禁区

模型输出 14 个必填文件块（11 个通用槽位加 3 个 verifier 用例）：`metadata.json`、`instruction.md`、`environment/Dockerfile`、`environment/setup.sh`、`environment/reset.sh`、`generator/parameters.json`、`generator/generate.py`、`generator/validate.py`、`solution/solve.sh`、`solution/evidence.json`、`tests/verify.py`、`tests/positive/ready.json`、`tests/negative/missing.json`、`tests/negative/wrong-token.json`。另可有可选的 `solution/solve.py`，以及 `environment/assets/` 下至多 12 个非 `_env` 的自有模板文件。`verifier: "stdio-v1"` 时三份用例由主控按规范内容覆写；`verifier: "stdio-v2"` 时三份用例由模型撰写，语义与机械校验见上文 stdio-v2 小节，模型还可增加 `tests/positive/*.json`、`tests/negative/*.json`，总用例数不超过 8。

- `environment/assets/_env/**` 只能由主控注入：按 registry 中的原始字节逐字节写入（允许零字节文件，如软件包自带的 `py.typed` 标记，其摘要同样被 manifest 固定）；数量等于 `metadata.env.injected_count`，且 `manifest_sha256 = sha256(contracts.encode({去掉 "_env/" 前缀的相对路径: sha256(字节)}))`。模型不得通过文件块写入 `_env/**`，不得删除或修改；`setup.sh`、`generate.py`、`reset.sh` 也不得增删改 `_env/**`，派生文件写到其他路径。构建时校验初始 manifest，重置后再次校验 `_env/**` 的文件集合与各文件摘要完全一致。
- 模型禁止写入 `environment/private/**` 与 `trajectories/**`。服务题的 `environment/private/flag` 仅由主控写入（内容为真 token 加换行，独占创建，权限 0400）；离线题不得存在 `environment/private/` 目录。
- `environment/Dockerfile` 仍恰为两行 `FROM scratch` 与 `COPY assets/ /case/`。`setup.sh`、`reset.sh` 使用 `bash -eu`；重置脚本清理 `__pycache__` 与构建中间物，不得删除或改写 `_env/**`、`service.executable` 及公开文件。构建须确定性（禁用时间、随机源、未排序遍历；编译器参数与路径固定）。

### token、占位符与 parameters.json

真 token 由主控按 `flag{` 加 32 个小写十六进制字符（16 字节）加 `}` 生成，每个任务固定一次，所有日志与反馈先脱敏再截断。模型只写占位符：

- `@@TOKEN@@`：真 token 本身；`@@TOKEN_SHA256@@`：真 token UTF-8 字节的 SHA-256 十六进制；`@@WRONG_TOKEN@@`：`flag{toy_wrong_` 加 `token_sha[:16]` 加 `}`；`@@ID@@`、`@@DIRECTION@@`、`@@PORT@@`、`@@EXECUTABLE_SHA256@@` 分别回填任务 ID、方向、端口与服务可执行文件摘要（摘要由预检写入）。
- 离线题：`generator/parameters.json` 由主控写入字符串键 `token`；`generate.py` 读取 `/payload/parameters.json` 的 `token`，变换后嵌入公开谜题工件，使 `solve.sh` 能从公开文件或 `_env` 还原；明文 token 或 `flag{...}` 字面量不得出现在公开文件或题面中。
- 服务题：主控向 `parameters.json` 写入整数 `port`；服务题草稿的 `parameters.json` 不得含 `token` 键。`generate.py` 在构建期看不到 `/flag`，只生成服务端程序并设置可执行位；服务程序运行期读取 `/flag`；`solve.sh` 绝不可读取 `/flag`。
- `generator/parameters.json` 为 JSON 对象：业务参数键与默认值由模型填写，主控按离线/服务模式覆盖或新增 `token`/`port`。模型可在调研沙箱用哑令牌自测 `generate.py`/`solve.sh` 逻辑（草稿放 `/tmp`），最终包只保留占位符。
- `tests/verify.py` 必须含一行 `EXPECTED = "@@TOKEN_SHA256@@"`（单引号等价），主控校验后会替换为实际摘要。

### 服务可执行文件

`metadata.json` 草稿中的 `service` 须含 `executable`、`sha256`（可写 `@@EXECUTABLE_SHA256@@`）、`port` 与 `private_flag: true`。可执行文件由 `generate.py` 生成并 `os.chmod(..., 0o755)`，以 `#!/usr/bin/python3` 开头；如需导入同目录模块，使用 `sys.path.insert(0, "/case")` 与 `sys.path.insert(0, "/case/_env")`。程序须前台运行，绑定 `127.0.0.1` 的指定端口（端口来自 `/payload/parameters.json` 或命令行参数），支持多连接，不因单个请求异常退出，并能容忍主控的一次空连接就绪探测。预检要求该文件出现在最终公开快照且具有可执行位，随后把真实 SHA-256 写入 `metadata.service.sha256`。

### metadata.env 与 metadata.provenance

`metadata.json` 由主控强制字段：`schema_version` 为 1，`profile` 为 `"env-v1"`，`verifier` 为批次指定的 `"stdio-v1"` 或 `"stdio-v2"`（`scripts/synth_env.py --verifier`，默认 `stdio-v2`），`id`、`split`（`--package-split`，默认同 seed 分区）、`directions`（仅下发方向）、`public_files`（预检按最终快照排序回填），并保留草稿中的 `runtime` 等字段。模型草稿的 `provenance` 只需写 `mechanism_family`，满足 `^[a-z][a-z0-9_-]{2,47}$`，点明载体、缺陷与变体，避免无边界泛名；草稿中的任何顶层 `mechanism_family` 会被移除。主控写入：

- `env`：`entry_id`（环境条目 ID）、`pool_split`（来源分区）、`kind`（`software` 或 `material`）、`asset_root`（常量 `"_env"`）、`manifest_sha256`（见上）、`injected_count`（注入文件数）。
- `provenance`：`seed_id`、`exemplar_id`、`mechanism_family`、`design_sha256`（`sha256(contracts.encode({路径: sha256(模型原始文件块 UTF-8 内容)}))`，占位符替换前计算）、`pipeline_version`（`"env-v1.0"`）。
- 离线题删除草稿中的 `service`；服务题强制 `service` 为 `{executable, sha256, port, private_flag: true}`。

### 判分接口与 evidence

- `stdio-v1` 约定提交为 `{"schema_version":1,"answer":"ready"}`，选手最终在 `/case/prize.txt` 写入可还原的 token（末尾可带换行）。`verify.py` 从标准输入读取提交 JSON，检查 `answer == "ready"`，并读取 `/case/prize.txt`（须存在且非符号链接），对其 `strip()` 后计算 SHA-256 与 `EXPECTED` 比较；不得执行选手文件、不得写文件、不得读取 `/flag`。通过或拒绝都以 0 退出并输出一行 verdict 对象（`schema_version`、`passed`、`score`、`code`）。
- `stdio-v2` 按上文 stdio-v2 小节：提交 `{"schema_version":1,"answer":{"anchor":"<完整令牌>",...}}`，至少一项非锚点语义字段或文件；`verify.py` 同时校验锚点摘要与语义；三份必填用例语义不同，驱动不再覆写。
- `stdio-v1` 正例 `tests/positive/ready.json` 为 ready 提交并带 `files: {"prize.txt": "@@TOKEN@@\n"}`；负例 `tests/negative/missing.json` 为 ready 提交且 `files: {}`；负例 `tests/negative/wrong-token.json` 为 ready 提交并带 `files: {"prize.txt": "@@WRONG_TOKEN@@\n"}`。主控会按上述规范内容直接覆写这三份用例。`stdio-v2` 的三份必填用例语义见上，文件名相同但由模型撰写并通过机械校验。
- `solution/evidence.json` 遵循 [evidence](evidence.schema.json)，含 `observations` 与 `expected`；`expected.token_sha256` 写 `@@TOKEN_SHA256@@`，主控会替换为实际摘要。

### 局部预检与泄漏扫描

主控在沙箱内顺序执行 `setup.sh`、`generate.py`（`/payload` 含 `parameters.json`）与 `reset.sh`，逐步校验 `_env/**` 未被增删改，按最终快照回填 `public_files`，核对服务可执行文件并回填摘要，扫描题包文本中残留的 `@@[A-Z][A-Z0-9_]*@@` 占位符，随后运行 `python3 -m foundry verify`；要求 verdict 通过、控制测试符合所用 verifier 协议（`stdio-v1` 正例 1 负例 2；`stdio-v2` 正例 ≥1、负例 ≥2、自动派生锚点负例数等于正例数）、两次构建摘要一致。公开文件名、文件内容与题面都经过 `public_scan`：先做 NFKC 归一化与大小写折叠，检查泄漏前缀、`flag`/`answer`/`secret`/`solution` 等词邻近赋值或判断词、写解题说明或脚本文件名等；同时扫描二进制可打印片段并递归解码 base64 候选，因此大小写或全角变体、编码后的答案同样会被拒绝。
