# rev 模板（灯笼记分牌）

对应样例：`tests/packages/challenge_000003`（资产来自 `tests/sources/lantern.c`，
可用 `scripts/build_lantern.py` 复现）；对应提示词：`prompts/generator-rev.txt` /
`prompts/solver-rev.txt`。

## 目标形态

- `environment/assets/lantern.c.in` 是 dev-only toy 记分服务模板：每连接读最多 5 字节行，
  仅接受大写字母；`BEST` 查询当前最高分；否则按相邻去重累加 `L/M/N` 权重，达到门槛时
  读取 `/flag` 并回送 `WIN <令牌>`，未达门槛回送 `SCORE n`；本地无 `/flag` 时达标返回
  `NO PRIZE`，可用于动态验证候选输入。
- `generator/parameters.json`：`{"max_length":4,"win_score":15,"weights":{"L":5,"M":3,"N":2}}`。
  渲染后必须与模板源一致，编译参数固定为 `-O2 -Wall -Wextra -Werror
  -D_FORTIFY_SOURCE=2 -fstack-protector-strong -fPIE -pie -Wl,-z,relro,-z,now -s`，
  两次构建字节一致（样例摘要 `fbbc38be...`）。`reset.sh` 删除 `lantern.c` 与
  `lantern.c.in`，最终 `public_files` 只保留剥离符号的 `["lantern"]`（不公开源码）。
- `generator/validate.py` 断言模板源已清理、ELF 魔数、可执行位、关键字符串
  （`BEST`/`SCORE`/`NO PRIZE`/`WIN %s`/`INVALID`/`/flag`）。

## 需要按新实例替换的占位符（`solution/solve.sh.tmpl`）

| 占位符 | 样例值 | 含义 |
|---|---|---|
| `@@PORT@@` | `23613` | `metadata.service.port` 与题面端口 |
| `@@WINNING_INPUT@@` | `LMLM` | 能让服务返回 WIN 的输入行（样例得 16 分 ≥ 门槛 15） |

模板中的其他占位符（`@@ID@@`、`@@EXECUTABLE@@`、`@@EXECUTABLE_SHA256@@`、
`@@TOKEN@@`、`@@TOKEN_SHA256@@`、`@@WRONG_TOKEN@@`）见上级总览。

## 设计注意

- 服务为单进程顺序 `accept`，不 fork；读取循环遇到空连接（就绪探测）直接返回并继续监听，
  已用 `SO_RCVTIMEO` 限制单连接阻塞。
- 记分逻辑保持很小、可静态还原；胜出输入应可由权重与门槛手算或枚举得到。`win_score`
  不得超过 `max_length * max(weights)`，否则生成器拒绝。
- 公开二进制不得含符号（`-s`），题面不写得分公式、门槛或胜出输入。
- 本地运行二进制只能看到 `NO PRIZE`（沙箱选手侧没有 `/flag`），`WIN` 只可能来自真实服务；
  参考解不打印令牌，只写入 `/case/prize.txt`。

## 自验

```bash
.venv/bin/python -m foundry verify tests/packages/challenge_0000XX
.venv/bin/python -m foundry play tests/packages/challenge_0000XX --prompt prompts/solver-rev.txt
```
