# pwn 模板（玩具闸门）

对应样例：`tests/packages/challenge_000004`；对应提示词：`prompts/generator-pwn.txt` /
`prompts/solver-pwn.txt`；对应资产模板：`tests/packages/challenge_000004/environment/assets/gate.c.in`。

## 目标形态

- `environment/assets/gate.c.in` 是一份 dev-only toy C 服务模板：接受回环连接，读一行
  `tag`（最多 63 字节）经 `dprintf(fd, tag)` 回显（格式化字符串泄漏），再按 `note_limit`
  字节读入 `note[48]`（栈溢出）；带 `-fstack-protector-strong`、`-fPIE -pie`、RELRO、
  `-D_FORTIFY_SOURCE=2`。程序内 `prize()` 读取 `/flag` 并以 `WIN <令牌>` 回送后 `_exit(0)`。
  每个连接 `fork()` 子进程处理，崩溃不影响监听父进程；`SIGCHLD` 忽略回收。
- `generator/parameters.json`：`{"banner":"hello","note_limit":192}`。`banner` 只允许
  `[a-z0-9_]{1,16}`；`note_limit` 取 176–240（必须覆盖 176 字节利用负载）。
- `generate.py` 渲染 `gate.c` 并用固定参数调用 `gcc`（`-O2 -Wall -Wextra -Werror
  -Wno-format-security -D_FORTIFY_SOURCE=2 -fstack-protector-strong -fPIE -pie
  -Wl,-z,relro,-z,now`）生成可执行 `gate`；`reset.sh` 删除 `gate.c.in` 并修正权限，
  最终 `public_files` 为 `["gate", "gate.c"]`。

## 需要按新构建重算的占位符（`solution/solve.sh.tmpl`）

样例构建（上述 gcc 参数 + 当前模板）的实测常量如下；修改模板结构或编译参数后，用
`objdump -d gate` 在沙箱内重新核对槽位与偏移，不要照搬：

| 占位符 | 样例值 | 含义 |
|---|---|---|
| `@@BANNER@@` | `hello` | 题面/回显前缀，`solve.sh` 用它截取泄漏正文 |
| `@@LEAK_SLOTS@@` | `30` | 连续 `%p` 的数量（60 字节，需 ≤ 63 字节 tag 上限） |
| `@@CANARY_SLOT@@` | `20`（0 起下标，第 21 槽） | 栈 canary 在 `%p` 序列中的位置 |
| `@@RETURN_SLOT@@` | `26`（第 27 槽） | `handle` 返回到 `main` 的地址槽 |
| `@@RETURN_OFFSET@@` | `0x1423` | 该返回地址相对 PIE 基址的偏移 |
| `@@CANARY_OFFSET@@` | `120` | note 起点到 canary 的字节数 |
| `@@GAP_TO_RETURN@@` | `40` | canary 之后到返回地址之间的填充 |
| `@@PRIZE_OFFSET@@` | `0x1680` | `prize` 函数相对 PIE 基址的偏移 |
| `@@PAYLOAD_LEN@@` | `176` | 溢出负载总长度（须 ≤ `note_limit - 1`） |

## 设计注意

- glibc 对有缺口或未从 1 开始的 `%N$` 位置参数会打印 `*** invalid %N$ use detected ***`
  并中止，泄漏请用连续 `%p`（或从 1 起连续的位置参数）。相邻 `%p` 输出没有分隔符
  （`0x...0x...`），解析时按字面 `0x`/`(nil)` 边界切分，不要用会吞掉下个 `0x` 前导 0
  的贪心正则。
- 泄漏与溢出需在 30 个 `%p`（60 字节）与 `note_limit-1` 字节内完成；canary 最低字节为 0，
  负载须保留原 canary 并 8 字节对齐返回地址。
- 不要把 `system`/`execve`、任意路径读取或 shellcode 放进玩具服务；只允许 `prize()` 读取
  固定 `/flag`。
- 服务必须能接受 `pair.py` 的空连接就绪探测并继续监听；每个连接 fork 子进程，子进程
  `_exit()` 而非 `return` 崩溃到父进程。

## 自验

```bash
.venv/bin/python -m foundry verify tests/packages/challenge_0000XX
.venv/bin/python -m foundry play tests/packages/challenge_0000XX --prompt prompts/solver-pwn.txt
```
