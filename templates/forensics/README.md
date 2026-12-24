# forensics 模板（玩具卷镜像）

对应样例：`tests/packages/challenge_000007`；对应提示词：
`prompts/generator-forensics.txt` / `prompts/solver-forensics.txt`；对应资产模板：
`templates/forensics/environment/assets/toyfs.py.in`。

## 目标形态

- 无服务、无 `environment/private/flag`：令牌明文只放在私有的
  `generator/parameters.json` 与 `tests/positive/*.json`，`tests/verify.py` 只保存
  `sha256(token.strip())` 常量。
- `generate.py` 按 `generator/parameters.json` 生成三样公开文件：
  `evidence.img`（自制 `toyfs` v1 卷镜像）、`toyfs.py`（由 `toyfs.py.in` 渲染的只读
  目录/读取工具）、`audit.log`（挂载与条目变更日志）。`reset.sh` 删除模板
  `toyfs.py.in`，最终 `public_files` 为 `["audit.log", "evidence.img", "toyfs.py"]`。
- 卷布局（全部小端）：
  - 扇区 128 字节、条目 32 字节；扇区 0 为头部
    `<8sHHHHHH`（魔数、版本 1、扇区大小、扇区数、条目数、目录扇区 1、数据起始 2）；
  - 扇区 1 为目录，每条 `<12sBBHBB6H2x>`：名称、标志（1 live / 2 deleted）、掩码
    种子 `key`、存储载荷字节数、扇区数、保留字节、6 个扇区号；
  - 文件载荷 = `zlib.compress(plaintext)` 按 `(key + mask_mul*i) & 0xff` 逐字节掩码，
    按 128 字节块放进目录列出的扇区（可非连续、乱序、跨扇区）。
- 令牌藏在已删除条目 `sealed.bin` 的记录里：明文为
  `toyfs sealed record v1\n<令牌>\n` 加确定性伪随机填充，整体压缩并掩码后分片存放；
  `toyfs.py cat` 会拒绝读取已删除条目，解题需按目录扇区链自行调用同一解码逻辑。
- `generator/parameters.json`：
  `{"token":"...","key":90,"fragments":[8,6,9],"magic":"TOYIMG1","mask_mul":17}`。
  `key` 取 1–255；`fragments` 是 3–4 个 5–30 的不重复扇区号（可乱序）；`magic` 匹配
  `[A-Z0-9]{4,8}`；`mask_mul` 是 1–255 的奇数。

## 变体参数

改 `token`、`key`、`fragments`、`magic`、`mask_mul` 即可得到新题；`generate.py` 会
检查参数范围、载荷容量与令牌长度，并把 `magic`/`mask_mul` 渲染进 `toyfs.py`。
新令牌需同步更新 `verify.py` 摘要、正例、错误令牌负例与 `evidence.json` 的
`expected.deleted_entries` 等字段。若修改镜像布局（扇区大小、条目字段或记录格式），
要同时改 `toyfs.py.in`、`generate.py`、`validate.py` 与 `solve.sh.tmpl`。

## 占位符表

| 占位符 | 样例值 | 含义 |
|---|---|---|
| `@@ID@@` | `challenge_000007` | 题包 ID |
| `@@DIRECTION@@` | `forensics` | 方向标签 |
| `@@PUBLIC_FILES@@` | `["audit.log","evidence.img","toyfs.py"]` | 最终公开文件 JSON 数组 |
| `@@IMAGE@@` | `evidence.img` | 卷镜像文件名（`generate.py` 固定） |
| `@@TOOL@@` | `toyfs.py` | 公开工具文件名（`generate.py` 固定） |
| `@@LOG@@` | `audit.log` | 审计日志文件名（`generate.py` 固定） |
| `@@TOKEN@@` | 见样例 `parameters.json` | 令牌明文（仅私有文件） |
| `@@TOKEN_SHA256@@` | 样例令牌摘要 | `sha256(token.strip())`，写入 `verify.py` 与 `evidence.json` |
| `@@WRONG_TOKEN@@` | 同格式错误令牌 | 负例内容 |
| `@@MAGIC@@` | `TOYIMG1` | 卷头魔数与 `toyfs.py` 常量 |
| `@@KEY@@` | `90` | 已删除条目的掩码种子 |
| `@@FRAGMENTS@@` | `[8, 6, 9]` | 已删除条目的扇区链（JSON 数组） |
| `@@MASK_MUL@@` | `17` | 掩码步长（奇数） |
| `@@DELETED_NAME@@` | `sealed.bin` | 已删除条目名 |

## 设计注意

- 公开镜像与工具里不得出现令牌明文、简单 base64 或 `flag{`；令牌先压缩再掩码，
  公开扫描只会看到高熵字节与格式常量。
- `evidence.img` 与 `toyfs.py` 的魔数、步长必须一致；所有扇区写入按顺序覆盖，
  未分配扇区保持零，两次独立构建字节一致。
- 已删除条目的压缩载荷要真正跨越 `len(fragments)` 个 128 字节块（样例 331 字节 → 3 块，
  扇区链乱序 `[8, 6, 9]`），这样必须按目录扇区链拼接而不能顺序读。
- 公开工具只保留读取 live 条目的能力，但源码里保留了解码函数，方便 `solve.sh` 通过
  `importlib` 复用；参考解只写 `/case/prize.txt`，终端仅输出提交 JSON。
- 避免在公开文件/题面出现 `flag{`、`writeup`、`解法`、`题解` 等词；`audit.log` 与
  `toyfs.py` 的注释保持中性。

## 自验

```bash
.venv/bin/python -m foundry verify tests/packages/challenge_0000XX
.venv/bin/python -m foundry play tests/packages/challenge_0000XX --prompt prompts/solver-forensics.txt
```
