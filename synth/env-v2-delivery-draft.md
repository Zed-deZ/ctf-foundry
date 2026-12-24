# env 题交付/判分契约草案：verifier `stdio-v2`

状态：已实施（2026-12-24；第 10 节四项决定已落地，实现见 `contracts/PACKAGE.md`、`contracts/metadata.schema.json`、`foundry/challenge.py`、`scripts/synth_env.py`、`scripts/verify.py`、`prompts/env_agent.txt` 与 `tests/test_env_v1.py`）
范围：`profile: env-v1` 题包，替换现行 `verifier: stdio-v1` 的固定交付约定。
不变：环境池注入、`_env` 不可变、确定性构建、`public_scan`、只读沙箱判分、
1 份以上正例 + 2 份以上负例的控制用例机制、参考解验收（`acceptance`）、
`verdict` schema、submission ≤ 64 KiB、verdict ≤ 4 KiB、token 外部锚点。

---

## 1. 背景与目标

`stdio-v1` 把交付终点写死为“把 token 写进 `/case/prize.txt`、提交
`{"schema_version":1,"answer":"ready"}`、verify.py 比对 `sha256(prize.txt.strip())`”，
答案形态只有一个不透明字符串，`answer` 字段是常量，控制用例由驱动覆写为固定三份。
出题模型只能倒推成“从 `_env` 还原 token”一种题型。

`stdio-v2` 放开三件事：

1. **答案形态**：`answer` 携带题目自定义的结构化 JSON，必须是对象且包含锚点字段
   `anchor`（还原出的完整 token 字符串）；其余字段由题目定义并在题面写清。
2. **校验逻辑**：`verify.py` 由题目自行实现语义校验（锚点 + 至少一项公开可推导的
   其他事实/文件），不再限定只做文件哈希比较。
3. **控制用例**：由题目提供正例/锚点负例/语义负例，驱动负责占位符展开和机械校验，
   并额外从每个正例自动派生一份锚点负例，不再覆写固定三份。

外部锚点仍然保留：token 由驱动生成并注入，`verify.py` 只拿到它的 SHA-256
（`EXPECTED`），选手必须真的还原出 token 才能通过锚点检查；语义字段也须由公开
文件/`_env` 推导，避免 solve/verify 自洽绕过。

---

## 2. 版本与兼容

- `metadata.profile` 仍为 `env-v1`（环境装配流程不变）。
- `metadata.verifier` 从常量 `"stdio-v1"` 扩为枚举 `["stdio-v1", "stdio-v2"]`。
  - 既有题包保持 `stdio-v1`，行为完全不变，继续可验收、可判分。
  - 新合成批次写 `"stdio-v2"`。
- 机制层 `Challenge.grade` / `Challenge.check_verifier` / `Attempt` 本身已与题型无关，
  不改；`stdio-v1` 的特判（`EXPECTED` 行格式、`prize.txt` 语义、固定三用例）只存在于
  `scripts/synth_env.py` 的装配/预检与 `prompts/env_agent.txt`，v2 也改这两处。
- `contracts/submission.schema.json`、`contracts/verifier-case.schema.json`、
  `contracts/verdict.schema.json` 无需改动（`answer` 本来就是任意 JSON）。
- 需要改的 schema 只有 `contracts/metadata.schema.json`（`verifier` 枚举）以及可选的
  `evidence` 说明文档。

---

## 3. 选手交付契约（stdio-v2）

### 3.1 提交对象

- `solution/solve.sh` 在 `/case` 中运行，结束时 stdout **只输出一行** submission JSON：

```json
{"schema_version":1,"answer":{"anchor":"<完整 token>","字段A":...,"字段B":...}}
```

- 整份 submission ≤ 64 KiB（沿用 `grade` 限制）。
- `answer` 必须是 JSON 对象（不能是裸字符串/数组/数字/布尔/null）。
- `answer.anchor` 固定为完整 token 字符串（去掉首尾空白后应与 token 完全一致，
  verify.py 建议按 `strip()` 后比对）。字段名固定为 `anchor`，便于驱动自动派生
  锚点负例，也避免每题自己约定字段名。
- `answer` 的其他字段：至少 1 个，含义、类型、格式、精度（大小写、排序、分隔符、
  数值范围等）全部写在 `instruction.md` 里；可由公开文件或 `/case/_env/**` 推导或
  从服务交互得到。可以有嵌套对象/数组。
- 不允许把 token 或答案字段打印到 stdout/stderr（只允许那一行 submission JSON）；
  中间文件放 `/tmp`。

### 3.2 交付文件

- 不再强制 `/case/prize.txt`。
- 若题目需要文件产物（如修复后的文件、导出报告、解析结果文件），在
  `instruction.md` 中明确路径与格式；`solve.sh` 把它们留在 `/case` 内即可，
  `Attempt.submit` 的 `terminal.finish()` 会捕获最终 `/case` 状态，`verify.py` 在
  只读挂载的最终 `/case` 上检查。
- 控制用例的 `files` overlay 只能写 UTF-8 文本（每份 ≤ 64 KiB、最多 16 个）。
  因此需要参与控制用例校验的文件产物必须是文本格式（JSON/CSV/PEM/文本日志等）；
  二进制产物无法用 overlay 复现，尽量把可判定结果放进 `answer`，文件仅作辅助。

### 3.3 公开题面（instruction.md）要求

- 说明 `answer` 对象的完整字段表（含 `anchor` 必须是还原出的完整 token 字符串）、
  是否要求额外文件及其路径格式、提交方式（向 stdout 打印一行 submission JSON）。
- 不写解题步骤；不出现 token 明文、`flag{` 字面量、外链、LEAK 禁忌词
  （沿用 `public_scan` 规则）。
- 不再出现 `prize.txt` / `answer: ready` 这套固定话术。

---

## 4. `tests/verify.py` 契约（stdio-v2）

- 从 stdin 读取 submission JSON；在只读的最终 `/case` 上运行；通过或被拒都以退出码 0
  结束，stdout 只输出一行 `verdict` JSON（schema 不变，`passed == (score == 1)`，
  `score` 取值 0/1，`code` 满足 `^[a-z][a-z0-9_-]*$`）。
- 必须包含一行锚点常量占位符（装配期替换为真 token 的 SHA-256）：

```python
EXPECTED = "@@TOKEN_SHA256@@"
```

  沿用这一行的目的：包内不出现 token 明文，同时给 verifier 一个可校验锚点的隐藏值。
- 锚点校验：对 `answer["anchor"]`（可 `strip()`）计算 SHA-256，与 `EXPECTED` 比较；
  比较失败必须拒绝。
- 语义校验：必须校验 `answer` 的其他字段和/或交付文件，对应用户题面公开的规则，
  至少一项独立于锚点的事实。不得只做锚点比较。
- 只读、不执行选手文件、不读 `/flag`、不读 `/payload` 以外的宿主路径、不联网；
  任何异常必须捕获并输出拒绝 verdict，不得崩溃或输出多行。
- `code` 至少区分 `ok` 与若干具体拒绝原因（如 `bad_anchor`、`bad_field_*`、
  `missing_file`、`bad_format` 等）。

---

## 5. 控制用例契约

### 5.1 槽位与职责

沿用现有 14 个必填槽位与三份用例文件名（兼容文件块协议），语义重新定义：

| 槽位 | stdio-v2 语义 |
| --- | --- |
| `tests/positive/ready.json` | 正例：完整合法 submission + 必要 `files` overlay；`answer.anchor` 写 `@@TOKEN@@` |
| `tests/negative/wrong-token.json` | 锚点负例：除 `answer.anchor` 为 `@@WRONG_TOKEN@@` 外其余字段/文件与正例一致（或至少结构合法） |
| `tests/negative/missing.json` | 语义负例：`answer.anchor` 为 `@@TOKEN@@`（正确锚点），但至少一个其他必需字段错误、缺失，或必需文件缺失 |

- 允许额外用例：`tests/positive/*.json`、`tests/negative/*.json`（总用例数建议 ≤ 8），
  装配白名单从固定 3 个路径放宽为两个模式；槽位校验仍要求上述 3 个必填文件存在。
- 所有用例的 `submission` 必须是合法 submission（`schema_version == 1` 且
  `answer` 为对象），否则 `grade` 会在进入 verify.py 前拒绝并让预检报错。
- `files` overlay 叠加在初始公开文件之上；可为空 `{}`；只能 UTF-8 文本。

### 5.2 占位符展开

装配期对用例 JSON 做**递归字符串替换**（`submission` 内所有字符串值 + `files` 所有值）：

- `@@TOKEN@@` → 真 token
- `@@TOKEN_SHA256@@` → 真 token 的 SHA-256 十六进制
- `@@WRONG_TOKEN@@` → `flag{toy_wrong_<digest16>}`
- `@@ID@@`、`@@DIRECTION@@`、`@@PORT@@` 同现有规则

展开后全包不得残留任何 `@@[A-Z][A-Z0-9_]*@@`。

### 5.3 驱动机械校验（装配期，替代原“规范覆写”）

对 `verifier == "stdio-v2"` 的题包：

1. 正例 ≥ 1 份；负例 ≥ 2 份。
2. 至少一份正例的原始 JSON 含 `@@TOKEN@@`（保证锚点是可还原的 token 字面量，
   而不是只写摘要或空串）。
3. `tests/negative/wrong-token.json` 原始 JSON 含 `@@WRONG_TOKEN@@` 且不含 `@@TOKEN@@`；
   `tests/negative/missing.json` 原始 JSON 含 `@@TOKEN@@`，且展开后与所有正例都不相同
   （按规范化 JSON 比较；允许只差非锚点字段或文件）。
4. **自动派生锚点负例**：由 `Challenge.check_verifier` 在 `verifier == "stdio-v2"`
   时对每份展开后的正例现场派生（不落盘）：复制其 `submission`，把
   `answer.anchor` 替换为由真实 anchor 计算的
   `flag{toy_wrong_<sha256(anchor)[:16]>}`，`files` 保持不变，作为额外负例要求
   verify.py 拒绝。派生要求正例 `answer.anchor` 是非空字符串且等于 token 字面量
   （装配期由第 2、3 条保证）。这样任何验证入口（`foundry verify`、验收、后续重验）
   都会覆盖锚点检查。
5. 预检不通过直接拒绝题包，报错指出失败的控制用例与原因。

### 5.4 预检结果统计（`controls`）

`Challenge.check_verifier` 返回计数；v2 在 `synth_env.py` 预检与 `scripts/verify.py`
审计中改为要求：

- `positive >= 1`
- `negative >= 2`（模型提供的负例，含 `wrong-token.json` 与语义负例 `missing.json`）
- `derived_negative == positive`（每份正例现场派生一份锚点负例）
- 所有正例通过、所有模型负例与派生负例均被拒绝
- `missing.json` 被拒绝（语义负例生效）
- 任何控制用例抛出异常或非 verdict 输出视为预检失败

`controls` 报告为
`{"positive": P, "negative": N, "derived_negative": P}`；旧 `stdio-v1` 仍按
`{"negative": 2, "positive": 1}` 检查。

---

## 6. 其余槽位调整

- `metadata.json`：`verifier` 写 `"stdio-v2"`；其余字段（`env`、`provenance`、
  `public_files`、`runtime`、`service`）不变，由驱动回填。
- `generator/parameters.json`：不变（离线 `"token":"@@TOKEN@@"`；服务 `"port":0` 且无
  `token` 键）。`generate.py` 仍用 token 构造公开工件、不得在公开文件出现明文。
- `solution/evidence.json`：schema 不变；`expected.token_sha256` 仍写
  `"@@TOKEN_SHA256@@"`，`expected` 可额外记录题目自定义的核对事实（如字段期望值、
  文件摘要），仅作存档不参与判分。
- `solution/solve.sh`：除 3.1/3.2 的交付变化外，其余约束不变（只读公开文件与
  `/case/_env`、服务题经 `localhost:$port` 交互、不得读 `/flag` 和 `/payload`、
  引用 `generator/`、写死答案、出现 token 或 `flag{` 字面量、使用叫
  `solve.py`/`exploit.py` 的中间文件）。

---

## 7. 实施改动清单（预计）

1. `contracts/metadata.schema.json`：`verifier` 改为
   `{"type":"string","enum":["stdio-v1","stdio-v2"]}`。
2. `prompts/env_agent.txt`：
   - 第四节“各槽位硬约束”中交付/verify/用例三段替换为本草案第 3–5 节；
   - 强调“answer 必须为对象且含 anchor；至少一个非锚点语义字段/文件；verify 必须
     校验语义；negative 分为 wrong-token 与 missing 语义负例”；
   - 保留占位符、LEAK、确定性、`_env` 不可变、服务题规则、14 槽位等条款。
3. `scripts/synth_env.py`：
   - `assemble_package`：按 `verifier` 分支；v2 不再覆写三份用例，改为递归展开占位符 +
     5.3 机械校验 + 生成自动锚点负例（仅写入预检内存结构或临时 package，不改变模型提交的
     三份文件内容）；
   - `EXPECTED` 行要求保留（两版共用）；
   - `preflight_and_wire`：v2 的 `controls` 统计校验替换精确等于 `{"negative":2,"positive":1}`；
   - `metadata.verifier` 写入按批次/参数决定（默认新批次 `stdio-v2`）。
4. `foundry/challenge.py`：`check_verifier` 按 `meta["verifier"] == "stdio-v2"` 分支：
   校验正例/负例计数与 `missing.json` 语义、为每份正例现场派生锚点负例并计入
   `derived_negative`；`grade` 不变。
5. `scripts/verify.py`：审计逻辑按 `verifier` 分支校验 `controls` 与用例结果。
6. `contracts/PACKAGE.md`：新增“verifier stdio-v2”小节，保留 stdio-v1 小节。
7. 测试：`tests/test_env_v1.py` 增补 v2 装配单测（占位符展开、机械拒绝、自动锚点负例、
   v1 兼容），并跑 `foundry verify` 全流程 smoke。

---

## 8. 样例（示意）

`instruction.md` 片段：

```text
从 /case/_env 下的表文件恢复完整令牌，并输出以下 JSON（单行打印到 stdout）：

{"schema_version":1,"answer":{"anchor":"<恢复出的完整令牌>",
 "record_count":<非空记录条数，整数>,
 "table_digest":"<按名称升序拼接 name:value 后 SHA-256 的小写十六进制>"}}

把最终 submission 打印一行到 stdout；不要打印令牌本身以外的调试输出。
```

`tests/positive/ready.json`（原始草稿，装配时替换占位符）：

```json
{"submission":{"schema_version":1,"answer":{"anchor":"@@TOKEN@@",
  "record_count":42,"table_digest":"<公开文件推导出的摘要>"}},"files":{}}
```

`tests/negative/wrong-token.json`：

```json
{"submission":{"schema_version":1,"answer":{"anchor":"@@WRONG_TOKEN@@",
  "record_count":42,"table_digest":"<公开文件推导出的摘要>"}},"files":{}}
```

`tests/negative/missing.json`：

```json
{"submission":{"schema_version":1,"answer":{"anchor":"@@TOKEN@@",
  "record_count":0,"table_digest":"<公开文件推导出的摘要>"}},"files":{}}
```

`tests/verify.py` 骨架：

```python
import hashlib, json, sys
EXPECTED = "@@TOKEN_SHA256@@"

def verdict(ok, code):
    print(json.dumps({"schema_version":1,"passed":ok,"score":1 if ok else 0,"code":code}))
    sys.exit(0)

def main():
    sub = json.load(sys.stdin)
    ans = sub["answer"]
    if sub.get("schema_version") != 1 or not isinstance(ans, dict):
        return verdict(False, "bad_shape")
    anchor = str(ans.get("anchor", "")).strip()
    if hashlib.sha256(anchor.encode()).hexdigest() != EXPECTED:
        return verdict(False, "bad_anchor")
    if ans.get("record_count") != <期望计数> or ans.get("table_digest") != "<期望摘要>":
        return verdict(False, "bad_fields")
    return verdict(True, "ok")

try:
    main()
except Exception:
    verdict(False, "error")
```

（示意中 `<期望计数>`、`<期望摘要>` 由题目从公开文件或 `_env` 推导写死在
verify.py 内，或由 verify.py 现场从 `/case` 读取公开文件计算；两者皆可，后者更省包
体积但要求验证逻辑自洽。）

---

## 9. 风险与限制

- **模型写的 verifier 变弱**：控制用例 + 自动锚点负例 + 验收参考解实跑是底线；
  仍可能漏检题面声明的某些字段。可通过“题面每个字段必须被至少一个负例覆盖”
  的机械规则或后续抽检加强，草案先不引入复杂静态分析。
- **自动锚点负例只替换字面量**：若 verify.py 允许锚点做编码/规范化等价（如大小写、
  去前缀），字面量替换仍会产生错误摘要从而被拒，不影响；但若答案把 token 拆散到
  多个字段，正例必须保证某一处出现完整 token 字面量（5.3 第 2 条）。
- **部分分**：`grade` 强制 `passed == (score == 1)`，v2 仍为二值；如需部分分需另改
  `grade` 约束，不在本期。
- **文件交付限制**：控制用例 `files` 仅支持 UTF-8 文本 overlay，二进制产物难以控制
  覆盖，建议结果放 `answer`。
- **既有题包**：16 道已验收 `stdio-v1` 题保持原契约可判分，不回改。

---

## 10. 已拍板决定（2026-12-24）

1. `answer.anchor` 字段名固定，值必须是还原出的完整 token 字符串；不引入
   `metadata.delivery.anchor_path`。
2. `tests/negative/missing.json` 强制作为语义负例：锚点正确（`@@TOKEN@@`）、至少一个
   其他必需字段错误/缺失或必需文件缺失；额外负例可自行增加。
3. 自动锚点负例不落盘，由 `Challenge.check_verifier` 对每份正例现场派生（把
   `answer.anchor` 换成 wrong token），所有验证入口都能覆盖。
4. 允许多份正例（`tests/positive/*.json`），但 `tests/positive/ready.json` 必填，且每份
   正例都必须含 `@@TOKEN@@` 并接受自动锚点负例检查。
