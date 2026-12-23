# CTF Foundry · 契约与运行骨架 v1

全新独立工程。当前只含两道手写开发题和三条手写格式夹具，未采集三池材料，也未接入生成或盲解模型。默认正式来源表和探针表为空。

| 使用者 | 入口 |
|---|---|
| 三池采集方 | [交接说明](contracts/README.md) · [离线预检包](collector-kit-v1.zip) |
| 题包作者 | [第九节目录、生命周期、verifier、终端协议](contracts/PACKAGE.md) |
| 维护方 | [策略格式](contracts/policy.schema.json) · [开发策略样例](tests/fixtures/policy.json) · [开箱验收结果](evidence/run.json) |
| 复核者 | [测试记录](evidence/tests.txt) · [交接班轨迹](evidence/challenge_000001.jsonl) · [展板复原轨迹](evidence/challenge_000002.jsonl) |

## 在本工程根目录运行

此工作区已建立独立 `.venv`。首次在另一台兼容机器上使用时运行 `make setup`。当前实测 Linux x86-64、系统 Python 3.9.5、Bubblewrap 0.4.0。需要开启非特权用户命名空间，具备 `python3-venv`、`make`、`/usr/bin/bwrap`、静态 `/usr/bin/busybox`、`/usr/bin/bash`、`/usr/bin/python3`、`ldd`、`prlimit` 和 `libseccomp.so.2`。系统 Python 的标准库须位于 `/usr/lib/pythonX.Y`。

```bash
make verify
```

该命令运行全部测试，再使用独立临时 SQLite 库从 CLI 执行三个池的开发条目入库、采样、导出与字节核对。两题分别独立复建两次，检查正反例，主动修改状态，重置并核对摘要，执行参考解，场外判分并检查完整事件序列。通过后更新 `evidence/`。原始尝试保留在每个题包的 `trajectories/` 下。尝试 ID 和耗时会变化，初始文件摘要应保持相同。

```bash
make test
make handoff
.venv/bin/python -m foundry verify tests/packages/challenge_000001
.venv/bin/python -m foundry verify tests/packages/challenge_000002
.venv/bin/python -m foundry play tests/packages/challenge_000001
```

最后一条命令读取 JSONL。按行输入 `{"command":"ls /case"}`、`{"reset":true}` 或 `{"submit":{"schema_version":1,"answer":0}}`。完整协议见[题包契约](contracts/PACKAGE.md)。`make handoff` 按白名单打包并在临时目录解压实测，交给采集方时只需分发该压缩包。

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

[运行时](foundry/runtime.py) 从固定系统工具和所需动态库复制出受限用户空间，校验其树摘要后只读挂载。依赖解析只对预定系统二进制执行。[沙箱](foundry/sandbox.py) 强制隔离用户、挂载、PID、网络、IPC、UTS 和 cgroup 命名空间，清空宿主环境，丢弃能力，使用 [seccomp](foundry/filter.py) 默认拒绝的系统调用白名单。只提供独立的临时工作副本、私有临时目录、最小设备和按阶段指定的只读载荷，不挂载宿主根目录、项目、进程文件系统或外部服务套接字。无外网路由，可使用本题回环网络。判分使用另一个命名空间和输入副本。隔离不可用时直接失败。

当前为同内核开发骨架。单步墙钟默认 10 秒，单流输出 256 KiB，单进程虚拟地址空间 256 MiB，单文件与跨阶段快照各限 16 MiB，另有限制 CPU 时间、进程和文件描述符数。未提供虚拟机级内核隔离、整组内存/磁盘硬配额或生产多租户防护。此运行配置只执行离线配方和受限的 Dockerfile 复制规则。更大型制品、专用工具链和完整 PTY 需另行扩展运行配置。
