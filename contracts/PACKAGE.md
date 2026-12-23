# 第九节题包和 verifier v1

完整样例见 [交接班](../tests/packages/challenge_000001) 和 [展板复原](../tests/packages/challenge_000002)。两者仅用于开发。题包由维护方保管，选手仅接收渲染后的公开题面、初始化后的 `/case` 和终端协议。请勿直接向选手分发整个目录。

```text
challenge_000001/
├── instruction.md
├── environment/
│   ├── Dockerfile
│   ├── setup.sh
│   ├── reset.sh
│   └── assets/
├── generator/
│   ├── generate.py
│   ├── parameters.json
│   └── validate.py
├── solution/
│   ├── solve.sh
│   └── evidence.json
├── tests/
│   ├── verify.py
│   ├── positive/*.json
│   └── negative/*.json
├── metadata.json
└── trajectories/
    └── attempt_<uuid>/events.jsonl
```

## 生命周期

1. 依据 [metadata](metadata.schema.json) 校验题目 ID、分区、方向标签、运行配置、精确文件白名单和验收协议。题面为非空 UTF-8 Markdown，最多 64 KiB。私有 [evidence](evidence.schema.json) 记录观察和预期事实。参数为 JSON 对象。
2. `offline-v1` 仅接受以下两行 Dockerfile。执行器将其解析为文件复制规则，在本机预制的隔离运行时中完成初始化。任意 Docker 指令、拉取镜像、访问 Docker 接口均不受支持。

   ```dockerfile
   FROM scratch
   COPY assets/ /case/
   ```

3. 顺序执行 `bash -eu /payload/setup.sh`、`python3 -ISB /payload/generate.py`、`bash -eu /payload/reset.sh`。每步使用独立沙箱，工作目录为 `/case`，只读挂入本步脚本。生成步骤另有 `/payload/parameters.json`。跨阶段仅复制普通文件快照，子进程、环境变量和 `/tmp` 随阶段销毁。
4. 初始文件集合须与 `public_files` 完全相同。所有公开路径、内容和题面经过泄漏扫描。随后在只读快照上运行 `python3 -ISB /payload/validate.py`，退出码必须为零。独立执行两轮上述构建，文件路径、字节和可执行位必须相同，任一不一致均拒绝启动。
5. 确定性重置直接使用已验证的内存快照，销毁旧终端、临时目录、进程及命名空间，再创建同一初始状态。对实际恢复的文件复算摘要。固定普通文件权限 0644/0755、目录权限 0755、修改时间 946684800。目录由文件路径推导，空目录、所有权、扩展属性和特殊文件不属于状态。禁止链接。运行中的时钟、随机源及进程号不作为重置数据。
6. `solution/solve.sh` 的内容作为一条多行 Bash 命令发给全新公开终端。命令需成功退出且仅输出一个提交对象，诊断请保存在文件中。参考解与独立玩家分属不同尝试。解答结束后关闭该 PID 命名空间，读取终态，再在另一个沙箱内判分。
7. 一次尝试允许多次重置，最多提交一次。提交、断开、异常和超时均进入销毁流程。按 [trajectory](trajectory.schema.json) 逐行记录题目、分区、尝试、角色、序号、相对时间及事件数据。轨迹包含提示词、命令、退出码、合并输出、提交、判分和销毁事件。参考解轨迹含私有内容，禁止提供给选手或混入独立求解轨迹。

## stdio-v1 判分接口

- 主控程序先按 [submission](submission.schema.json) 验证提交，限制编码后不超过 64 KiB，随后把单个 UTF-8 JSON 对象写入标准输入并关闭输入流。
- 启动 `/usr/bin/python3 -ISB /payload/verify.py`。该沙箱只读挂入选手终态 `/case` 和私有验收脚本，拥有独立的临时目录和网络。需要的期望事实应放在私有脚本中。不得执行选手文件或从选手目录导入模块。
- 标准输出限一个 [verdict](verdict.schema.json) 对象，最多 4096 字节。通过和拒绝都以 0 退出。`score` 位于 [0,1]，仅满分时 `passed` 为真。`code` 为简短机器标识。选手仅收到 `passed` 和 `score`。崩溃、超时、非法输出、重复键、非有限数值、矛盾结果均作为验收错误处理，无奖励。
- 正反例各至少一个，遵循 [verifier-case](verifier-case.schema.json)。每个测试从独立初始快照出发，`files` 以 UTF-8 文本在快照中创建或替换文件，`submission` 为对应提交。每个正例必须通过，每个负例必须拒绝。主控在 `verify` 和 `play` 时都运行这些控制测试。

一次提交及其判分示例如下。

```json
{"schema_version":1,"answer":{"count":3}}
```

```json
{"schema_version":1,"passed":false,"score":0.5,"code":"partial"}
```

## 选手终端协议

由主控启动 `play`。标准输出先写一行 `{"prompt":"..."}`，之后每行输入一个操作并读一行响应。下面三行依次执行命令、重置、提交。

```jsonl
{"command":"pwd; ls -A"}
{"reset":true}
{"submit":{"schema_version":1,"answer":0}}
```

命令响应中有 `exit` 和 UTF-8 的 `output`，终端合并 stdout 与 stderr。重置响应有 `reset` 摘要。单次输入行最多 65536 字节。Bash 会话保留工作目录、变量、文件和后台进程。用多行命令、管道或 here-document 提供程序输入。当前是命令流接口，未提供全屏 PTY。退出 shell 或破坏命令分帧会终止该会话。
