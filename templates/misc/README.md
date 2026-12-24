# misc 模板（玩具字母锁）

对应样例：`tests/packages/challenge_000008`；对应提示词：`prompts/generator-misc.txt` /
`prompts/solver-misc.txt`；对应资产模板：
`templates/misc/environment/assets/toyvault.py.in`。

## 目标形态

- 无服务、无 `environment/private/flag`：令牌明文只放在私有的
  `generator/parameters.json` 与 `tests/positive/*.json`，`tests/verify.py` 只保存
  `sha256(token.strip())` 常量。
- 逻辑谜题：`puzzle.json` 给出字母表、长度与若干猜测的 `exact`/`misplaced` 反馈
  （Mastermind 风格）；所有反馈共同确定唯一解锁码（长度为 `length`、字母取自字母表
  且不重复）。`generate.py` 穷举全部排列校验唯一性后才落盘。
- 保险库：`vault.bin` 的明文为 `marker + "\n" + 令牌 + "\n"`，用解锁码派生的
  SHA-256 流逐字节异或：
  `stream = sha256("<code>:0") || sha256("<code>:1") || ...`，取前 `len(vault.bin)` 字节。
  `toyvault.py`（由 `toyvault.py.in` 渲染）按同一规则尝试还原并输出令牌，错误解锁码
  只打印 `locked`。公开文件最终为 `["puzzle.json", "toyvault.py", "vault.bin"]`；
  `reset.sh` 删除 `toyvault.py.in` 并固定权限与可执行位。
- `generator/parameters.json`：
  `{"token":"...","alphabet":"ABCDEF","length":4,"secret":"DABE","guesses":["ADBF","CBDF","AEDF","DCBF"],"vault_file":"vault.bin","marker":"TOYVAULT1"}`。
  `alphabet` 匹配 `[A-Z]{4,6}` 且不重复；`length` 取 3–`len(alphabet)`；`secret` 是
  `alphabet` 中不重复的 `length` 个字母；`guesses` 为 3–8 条互不相同的合法排列且
  不得等于 `secret`；`vault_file` 匹配 `[a-z0-9][a-z0-9_.-]{0,23}`；`marker` 匹配
  `[A-Z0-9]{4,12}`。

## 变体参数

改 `token`、`alphabet`、`length`、`secret`、`guesses`，或改 `vault_file`/`marker`
（同时保持 `reset.sh` 的 chmod 文件名一致）即可得到新题。生成器会验证约束唯一性并
拒绝多解/无解参数；`guesses` 应与 `secret` 不同。新令牌需同步更新 `verify.py` 摘要、
正例、错误令牌负例与 `evidence.json` 的 `expected`（含 `unlock_code`）。

## 占位符表

| 占位符 | 样例值 | 含义 |
|---|---|---|
| `@@ID@@` | `challenge_000008` | 题包 ID |
| `@@DIRECTION@@` | `misc` | 方向标签 |
| `@@PUBLIC_FILES@@` | `["puzzle.json","toyvault.py","vault.bin"]` | 最终公开文件 JSON 数组 |
| `@@PUZZLE@@` | `puzzle.json` | 题面文件名（`generate.py` 固定） |
| `@@TOOL@@` | `toyvault.py` | 解锁工具文件名（`generate.py` 固定） |
| `@@VAULT@@` | `vault.bin` | 保险库文件名（来自 `parameters.vault_file`） |
| `@@TOKEN@@` | 见样例 `parameters.json` | 令牌明文（仅私有文件） |
| `@@TOKEN_SHA256@@` | 样例令牌摘要 | `sha256(token.strip())`，写入 `verify.py` 与 `evidence.json` |
| `@@WRONG_TOKEN@@` | 同格式错误令牌 | 负例内容 |
| `@@ALPHABET@@` | `ABCDEF` | 字母表 |
| `@@LENGTH@@` | `4` | 解锁码长度 |
| `@@GUESS_COUNT@@` | `4` | 反馈条目数 |
| `@@SECRET@@` | `DABE` | 样例解锁码（仅私有参数与 evidence） |
| `@@MARKER@@` | `TOYVAULT1` | 保险库明文首行标记 |

## 设计注意

- 令牌明文只存在于私有 `parameters.json` 与私有正例；`vault.bin` 是 SHA-256 流掩码
  后的字节，公开扫描不会看到明文或简单 base64；`puzzle.json` 与 `toyvault.py` 中不得
  出现令牌、解锁码或 `flag{`/`题解`/`解法` 等泄漏词。
- 样例 4 条猜测逐条把候选从 360 缩到 72 → 16 → 7 → 1，`generate.py` 会重新穷举验证
  唯一性；更换 `secret`/`guesses` 时先跑一次生成器确认不报 `unique` 错误。
- `toyvault.py` 从自身所在目录读取 `vault` 文件，运行不受当前工作目录影响；参考解
  `solve.sh` 自行穷举并解掩码，不调用工具打印令牌，只写 `/case/prize.txt` 并输出一行
  提交 JSON。
- 如果改变 `vault_file`，记得同步 `environment/reset.sh` 的 `chmod` 目标与
  `metadata.public_files`、题面占位符。

## 自验

```bash
.venv/bin/python -m foundry verify tests/packages/challenge_0000XX
.venv/bin/python -m foundry play tests/packages/challenge_0000XX --prompt prompts/solver-misc.txt
```
