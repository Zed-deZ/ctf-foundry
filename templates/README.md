# 类别模板总览

本目录是 pwn / rev / web 三类玩具题的**可复用出题骨架**；`prompts/generator-<类别>.txt`
是交给生成模型的类别化提示词，`prompts/solver-<类别>.txt` 是交给求解模型的类别化提示词。
三者配合方式：

1. 维护者入库环境/种子/范例素材后，用
   `.venv/bin/python -m foundry sample --split dev --seed <种子> --prompt prompts/generator-<类别>.txt`
   渲染出题提示词（`$context` 注入三池抽样 JSON）。
2. 生成器按 `templates/<类别>/` 的骨架在 `tests/packages/challenge_0000XX/` 落一个完整题包。
3. 求解时用
   `.venv/bin/python -m foundry play tests/packages/challenge_0000XX --prompt prompts/solver-<类别>.txt`
   （`$instruction` 注入公开题面）。

| 类别 | 模板目录 | 已验证样例 | 目标形态 | 服务端口（样例） |
|---|---|---|---|---|
| pwn | [pwn](pwn/) | `tests/packages/challenge_000004`（gate） | C 玩具 TCP 服务：格式化字符串泄漏 + 栈溢出 + ret2win | 23611 |
| rev | [rev](rev/) | `tests/packages/challenge_000003`（lantern） | 剥离符号的小型记分/校验 ELF 服务 | 23613 |
| web | [web](web/) | `tests/packages/challenge_000005`（vaultd） | 标准库 HTTP 玩具服务：信息发现 + SQLi 认证绕过 | 23615 |

## 通用约束（三类一致）

- 全部为隔离沙箱内的合成玩具靶标：仅回环 IPv4 127.0.0.1，无外网、无宿主执行、无真实目标；
  令牌是唯一凭证，只放在 `environment/private/flag`（0400），经 `service.private_flag`
  只读挂载为服务端 `/flag`。
- `schema_version` 保持 1；只使用现行契约字段（`metadata` 的可选 `runtime` 与 `service`），
  不改 `foundry/*.py`、`contracts/*.schema.json`、`contracts/README.md`、
  `collector-kit-v1.zip` 与旧题包。
- `Dockerfile` 只能两行（`FROM scratch` / `COPY assets/ /case/`）；初始化顺序
  `setup.sh` → `generate.py`（读取 `/payload/parameters.json`）→ `reset.sh`；最终文件集合
  必须与 `metadata.public_files` 完全一致，两次独立构建路径/字节/可执行位一致。
- `service` 四字段必填：`executable`（须在 `public_files` 且可执行）、`sha256`（初始化后
  文件摘要）、`port`（1024–65535）、`private_flag: true`。服务以
  `/case/<executable> <port>` 启动，必须能接受一次空 TCP 连接后继续监听；服务退出会连带
  关闭选手终端，所以 pwn 的崩溃路径必须在 fork 子进程里。
- 防泄漏统一采用 **prize.txt 协议**：公开题面只说明“把服务返回的令牌单行写入
  `/case/prize.txt` 并提交 `{"schema_version":1,"answer":"ready"}`”；`verify.py` 只比对
  `prize.txt.strip()` 的 SHA-256 与私有常量，不含令牌明文；`solve.sh` 只写文件、终端仅输出
  一行提交 JSON；公开资产、题面与轨迹中不出现令牌明文或解法步骤。
- 正反例固定 1 正 2 负（`controls == {"negative":2,"positive":1}`）：正例在 verifier-case
  的 `files` 中写入令牌文本，负例为缺少 `prize.txt` 与错误令牌。

## 实例化步骤

1. `cp -r templates/<类别> tests/packages/challenge_0000XX`，删掉 `*.tmpl` 后缀并按
   `README.md` 的占位符表替换。
2. 设计一个新的玩具变体（可改 `generator/parameters.json` 与资产模板中的常量，保持
   `gate.c.in` / `lantern.c.in` / `vaultd.py.in` 的占位符替换逻辑与 `generate.py` 一致）。
3. 选一个未占用端口填入 `metadata.json` 与题面。
4. 生成令牌（写入 `environment/private/flag`，权限 `chmod 400`），计算
   `sha256(token.strip())` 填入 `tests/verify.py` 与 `solution/evidence.json`，并把令牌与
   一个错误令牌分别填入 `tests/positive/ready.json`、`tests/negative/wrong-token.json`。
5. 按 `environment/assets` 模板与 `generate.py` 在沙箱内构建一次，取生成的可执行文件摘要填
   `metadata.service.sha256`（pwn/rev 也可复用 `scripts/build_lantern.py` 的
   `Sandbox().run(...)` 方式；不要直接在宿主执行目标程序）。
6. 自验（按顺序）：

```bash
.venv/bin/python -m foundry verify tests/packages/challenge_0000XX
.venv/bin/python -m foundry play tests/packages/challenge_0000XX --prompt prompts/solver-<类别>.txt
```

`verify` 输出须为 `passed: true`、`controls: {"negative": 2, "positive": 1}`、
`initial_sha256 == reset_sha256`；`play` 按 stdin 的 JSONL 操作执行命令/重置/提交。

## 占位符一览

| 占位符 | 含义 |
|---|---|
| `@@ID@@` | 题包 ID（`challenge_0000XX`，匹配 `^[a-z0-9][a-z0-9._-]*$`） |
| `@@DIRECTION@@` | 方向标签（`pwn` / `rev` / `web`） |
| `@@PUBLIC_FILES@@` | 最终公开文件 JSON 数组，如 `["gate", "gate.c"]` |
| `@@EXECUTABLE@@` | `service.executable`，须在 `public_files` 中 |
| `@@EXECUTABLE_SHA256@@` | 初始化后可执行文件的 SHA-256 |
| `@@PORT@@` | 服务端口（1024–65535） |
| `@@TOKEN@@` | 私有令牌文本（只出现在 private/flag 与私有 tests 的正例里） |
| `@@TOKEN_SHA256@@` | `sha256(token.strip())`，写入 `verify.py` 与 `evidence.json` |
| `@@WRONG_TOKEN@@` | 负例用的错误令牌 |
| 类别专用 | 见各目录 `README.md`（pwn 的槽位/偏移、rev 的胜出输入、web 的路由与注入载荷） |
