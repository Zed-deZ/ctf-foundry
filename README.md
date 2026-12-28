# CTF Foundry

**从三池素材到可验证 CTF 题包与 SFT 求解轨迹的合成、评测与数据管线。**

CTF Foundry 面向网络安全竞赛（CTF）任务自动合成：从环境池、种子池和示例池中抽取素材，由四角色（Author → Trial Solver → Reviewer → Final Solver）完成可重建题包的出题、独立试解、评审演化与盲解；并在冻结题包上重新采样多角色求解轨迹，经校验后导出监督微调（SFT）数据。

- **数据（Hugging Face 数据集仓库）**：[`galaxyKr/ctf-foundry`](https://huggingface.co/datasets/galaxyKr/ctf-foundry)（三池资源、688 个冻结题包、64K 筛选版 SFT 数据集、技术报告与配图）
- **技术报告**：[CTF-Foundry-Technical-Report.pdf](docs/technical-report/CTF-Foundry-Technical-Report.pdf)（中文，5 页，含 5 张矢量图）
- **历史契约文档（原 README）**：[docs/foundry-contract-v1.md](docs/foundry-contract-v1.md)

---

## 1. 数据存放在哪里

### Hugging Face 数据集仓库

完整数据存放在 Hugging Face 数据集仓库 [`galaxyKr/ctf-foundry`](https://huggingface.co/datasets/galaxyKr/ctf-foundry)，目录结构如下：

| 路径 | 内容 | 规模 |
| --- | --- | --- |
| `pools/entries/environment.jsonl` | 环境池条目（固定版本软件 / 真实材料，含资产清单与离线构建运行配方） | 351 条（software 193 / material 158） |
| `pools/entries/seed.jsonl` | 种子池条目（概念/机制/作用面/事件/场景，含实体与关系） | 1404 条 |
| `pools/entries/exemplar.jsonl` | 示例池条目（公开题面 statement） | 3000 条（train 2285 / eval 715） |
| `pools/receipts/environment.jsonl` | 环境条目经独立沙箱构建/运行/探针后的验证回执 | 351 份 |
| `pools/assets/<entry_id>/<path>` | 环境池引用的原始资产文件 | 4301 个文件，69.68 MB |
| `pools/assets_manifest.jsonl` | 资产逐文件 SHA-256 清单 | 4301 行 |
| `pools/usage.jsonl` | 全量 4755 条条目的 split 与消费计数 `uses` | 4755 行 |
| `pools/registry.sqlite` | 注册表一致快照（`entries`/`claims`/`assets` 三表，`integrity_check=ok`） | 81 MB |
| `pools/schemas/` | 三池 JSON Schema Draft 2020-12 + receipt/policy schema | 5 个文件 |
| `pools/manifest.json` | 池计数、文件大小与 SHA-256、注册表摘要 | — |
| `challenges/index.jsonl` | 688 个冻结题包的公开题面、元数据、来源、盲解状态与归档校验 | 688 行 |
| `challenges/packages/<challenge_id>.tar.gz` | 完整题包归档（题面、生成器、环境、参考解、判分器、轨迹） | 688 个；解压后 244.7 MB / 21,731 文件 |
| `challenges/manifest.json` | 题包类别/盲解/协议分布与归档汇总 | — |
| `sft/success/{train,val}.jsonl` | 首次通过尝试的会话轨迹（64K 筛选后） | 3985 + 457 = 4442 行 |
| `sft/failed/{train,val}.jsonl` | 被拒/未提交尝试的会话轨迹（64K 筛选后） | 276 + 14 = 290 行 |
| `sft/mixed/{train,val}.jsonl` | success ∪ failed，按 `sha256(messages)` 去重 | 4261 + 471 = 4732 行 |
| `sft/manifest.json` / `manifest_unfiltered.json` | 64K 筛选版与未筛选版导出清单 | — |
| `sft/sampling_summary.json` / `task_results.jsonl` | 688 题采样汇总与逐题结果 | 688 行 |
| `sft/verify_report.json` / `verify_report_unfiltered.json` | 独立校验报告（regrade + controls） | — |
| `sft/SHA256SUMS` | 导出数据与清单文件的 SHA-256 | — |
| `docs/technical-report/` | 技术报告 PDF、图合订版 PDF、`report.tex`、五图 SVG/PDF/PNG、绘图源码、统计摘要 | — |

这些数据的构建方式详见下文第 3、4 节；分目录说明见 HF 仓库内的 `pools/README.md`、`challenges/README.md`、`sft/README.md`。

### 本地工作区对应位置

| 数据 | 本地路径 |
| --- | --- |
| 三池注册表 | `.state/registry.sqlite`（`entries` 4755 / `claims` 16035 / `assets` 4301） |
| 冻结题包 | `synth/run-env-v1-*/challenge_<id>/`（按运行批次组织） |
| SFT 采样运行 | `sft/run-sft-20261228-full688/`（`plan.json`、`results.json`、`tasks/`、`summary.json`） |
| SFT 导出 | `sft/run-sft-20261228-full688/export/`（未筛选）、`export_64k/`（64K 筛选版） |
| 技术报告与图 | `docs/technical-report/`（同源副本位于 `reports/ctf-foundry-technical-report/`） |

`.state/` 与 `sft/` 不进 Git，分别保存密钥/注册表/运行状态与数 GB 采样数据。

---

## 2. 管线总览

![图 1 CTF Foundry 框架总览](docs/technical-report/figures/01-overview.png)

> **图 1** CTF Foundry 框架总览。出题、试解、评审和正式盲解共用同一模型，会话彼此隔离。评审者核对试解记录及脱敏后的参考解、生成程序和评分程序，可申请一次独立复核。橙线表示退回修改，修复不占演化轮次。正式盲解和训练轨迹采样各用一份冻结题包副本。

管线分为四层：

1. **三池采集与注册表**（第 3 节）：按采集契约收集 environment/seed/exemplar 条目，经预检、维护方复核、沙箱实测回执、去重与泄漏检查后写入 `.state/registry.sqlite`。
2. **env-v1 四角色自适应命题**（第 4 节，`scripts/synth_env.py` + `scripts/evolution.py`）：Author 出题 → 工程验收 → Trial Solver 独立试解 → Reviewer 六项检查与有界演化 → 择优冻结 → Final Solver 正式盲解。
3. **多角色 SFT 采样、导出与校验**（第 5 节，`scripts/sft_sample.py` / `sft_engine.py` / `sft_client.py` / `sft_export.py` / `sft_verify.py`）：在冻结题包副本上以 goals/planner/worker 三角色重新采样，导出 success/failed/mixed 三套数据，做组级划分、64K 长度筛选与独立重判校验。
4. **沙箱与基础设施**（第 6 节，`foundry/`）：Bubblewrap 命名空间、seccomp 白名单、只读运行时、回环服务监督、只读判分沙箱与受限工具链。

---

## 3. 三池采集与注册表

### 3.1 三类输入

- **环境池 environment**：`kind` ∈ {`software`（固定版本真实软件）, `material`（固定哈希数据/样本集）}。每条逐文件声明 `assets[{path,sha256}]`，给出离线配方 `recipe{profile:"offline-v1", build:[argv...], run:argv}`，入库前 `verification.status=pending`。它是题目「可观察现场」的来源。
- **种子池 seed**：`type` ∈ {concept, mechanism, surface, event, scenario}，字段 `title/summary/entities/relations`，只描述可创作的事实与关联，不预设题目或做法。它是题目主题与背景的来源。
- **示例池 exemplar**：只保留公开题面 `statement`（≤16384 字符），不含解题讨论、答案或私有元数据，作为命题表达与难度的参考。

公共字段：`schema_version=1`、全局唯一 `id`、`source.group/uri/license`、按来源组指定的 `split`（`train`/`eval`）、`directions` 方向标签。单个条目 ≤1 MiB，禁止重复键、非有限数字、额外字段和空白必填文本。

当前快照规模：

| 池 | 条目 | split | 来源组 | 备注 |
| --- | ---: | --- | ---: | --- |
| environment | 351 | train 351 | 315 | software 193 / material 158；资产 4301 文件 / 69,682,493 字节；351 份回执 |
| seed | 1404 | train 1404 | 7 | concept 233 / mechanism 281 / surface 404 / event 248 / scenario 238 |
| exemplar | 3000 | train 2285 / eval 715 | 545 | 六个方向各 500 条 |

三池各自 `uses` 合计均为 2095（一次合成任务各消费环境/种子/示例一条）。

### 3.2 采集、预检与入库

1. **离线预检**：采集方按 `contracts/README.md` 交付 `entry.json`（环境条目另附同级 `assets/`），用 `check.py` 做结构、可见文本和本地文件预检（不联网、不执行条目指令、不写库）。
2. **来源与分区**：维护方独立复核固定版本、来源授权、文件哈希与配方；策略（`config/policy.json`、`contracts/policy.schema.json`）为每个 `source.group` 指定唯一分区和 URI 前缀，重叠的跨分区前缀会被拒绝。
3. **环境实测与回执**：维护方在策略中为环境条目登记探针（输入摘要、目标制品路径与已知 SHA-256、运行标准输出、只读验证 argv 与预期输出）。**构建、运行、探针分别在全新沙箱中强制执行**，严格按字节比较，任一步失败即拒绝入库。通过后生成 `receipt`（`contracts/receipt.schema.json`），绑定输入、可信探针、运行时、构建快照、运行与验证输出；回执与原始输入分开存储。
4. **去重与泄漏扫描**：在 SQLite 写事务内重查全局 ID、规范化来源（忽略查询串/锚点/尾斜杠）、内容、来源组、环境资产哈希集合（单文件禁止跨分区复用）；题面/标题/摘要经 NFKC、大小写、标点、空白、数字归一化后比对；可疑 flag、题解标识、常见转义与可读 Base64 触发硬拒绝。指纹存入 `claims` 表（16035 行）。
5. **注册表**：`entries(id,pool,split,entry,receipt,uses)`、`claims(kind,value,split)`、`assets(id,path,data)` 三张表；环境资产的字节、文件与条目声明三者逐字节一致。`uses` 随合成抽样自增。

去重/泄漏检查基于文本启发式，会有误报和漏报，无法覆盖任意改写、压缩或隐写；真实来源与泄漏仍需抽检。同一来源组不得跨 train/val 划分。

---

## 4. env-v1 四角色自适应命题

同一运行内四个角色共用 `--model` 指定的同一模型，但**各有独立会话与独立环境副本**。一次命题从三池各取一条（方向匹配）：环境条目 → 可观察现场；种子 → 主题/实体/关系；示例 → 题面表达参考。

### 4.1 出题（Author）与题包装配

出题者在隔离终端中查看环境文件，按 RUN/FILE 协议分槽位提交 **14 个必填文件**（可另加可选 `solution/solve.py` 与至多 12 个环境模板文件）：

- `instruction.md`、`metadata.json`
- `environment/Dockerfile`、`environment/setup.sh`、`environment/reset.sh`
- `generator/parameters.json`、`generator/generate.py`、`generator/validate.py`
- `solution/solve.sh`、`solution/evidence.json`
- `tests/verify.py`、`tests/positive/ready.json`、`tests/negative/missing.json`、`tests/negative/wrong-token.json`（`stdio-v2` 下由模型撰写，可增加正负例、总数 ≤8；`stdio-v1` 下三份用例由主控按规范覆写）

凑齐 14 个必填槽位后系统自动装配：加入原始环境文件（置于 `_env/`）、展开本题专属校验值（token 摘要占位符），生成候选题包；通过工程验收的设计按版本保存。出题会话默认最多调用模型 100 次（`--max-steps 100`，含探索、交付与修复）。

![图 2 题包的内部结构与运行边界](docs/technical-report/figures/02-package.png)

> **图 2** 题包的内部结构与运行边界。左侧列出出题者交付的 14 个必备文件。系统在装配时加入原始文件，在作答时写入运行记录，两处以橙色标注。求解者只看到题面、公开工作区和终端。评分程序以只读方式核对提交内容和最终文件。

### 4.2 重建、工程验收与判分协议

- **固定参数重建**：`generate.py` 读取随题保存的 `parameters.json` 生成初始公开文件；`setup.sh` 准备工作目录，`reset.sh` 整理初始状态，`validate.py` 校验约定。同一版本每次构建使用同一组参数；生成程序只还原本题初始环境。
- **快照一致性**：公开文件的路径、内容与可执行权限合称快照；**两次独立构建必须得到相同快照**。冻结后重建还会核对 `initial_sha256`。
- **判分器控制**：要求 `verify.py` 接受所有正例、拒绝所有负例及由正例现场派生的锚点负例（把 `anchor` 换成 `flag{toy_wrong_<sha256(anchor)[:16]}>`），返回 `{"positive": P, "negative": N, "derived_negative": P}`，且 P≥1、N≥2、derived_negative=P。
- **参考解实跑**：参考解必须在新副本上实际完成作答并通过判分。
- **失败反馈**：任一检查失败会把脱敏错误回给出题者修改；工程验收失败与 Reviewer 的修复请求共享 **5 次**修复额度（`--max-repairs 5`）。与已评审版本完全相同的重复提交不消耗修复或演化次数。

判分协议（`stdio-v2`，当前 688 题中 670 题使用）：

- 提交为 `{"schema_version":1,"answer":{"anchor":"<完整令牌>", ...}}`；`anchor` 是还原出的完整 token 字符串，`verify.py` 对其计算 SHA-256 与私有期望值（`EXPECTED = "@@TOKEN_SHA256@@"` 占位符在装配时展开）比较；同时还必须至少包含一项可由公开文件、`/case/_env/**` 或服务交互推导的语义字段（或题面指定的终态文件）。
- `verify.py` 在只读沙箱中运行（`/usr/bin/python3 -SB /payload/verify.py`），只读挂入选手终态 `/case` 与私有脚本，不得执行选手文件或从选手目录导入模块；通过/拒绝都以 0 退出并输出一行 verdict（`contracts/verdict.schema.json`）。
- **只有满分才算通过**。`stdio-v1` 为历史协议（提交 `{"schema_version":1,"answer":"ready"}` + `/case/prize.txt`），仅 18 题使用。

### 4.3 Trial Solver 与 Reviewer

- **Trial Solver**：每个通过工程验收的候选题包都会在全新的 `Attempt` 中独立试解；它与正式答题者拥有相同的公开题面、终端、提交权限与调用预算（默认 **20 步**，`--blind-steps 20`），最多提交一次，看不到出题记录、参考解、生成器或判分器。
- **Reviewer**：独立会话、独立环境副本。输入为公开题面、环境信息、试解记录/轨迹摘要，以及脱敏后的参考解、生成器与 `tests/verify.py` 源码（不含作者历史、私有参数、答案和控制用例）。评审可在公开终端执行最多 **6 条**核对命令，不能提交答案或修改候选题包；连续 3 次无效评审则本题失败。

六项检查（每项都必须结合具体材料给出依据，证据不足即判 false）：

| 类别 | 检查 | 含义 |
| --- | --- | --- |
| 修复级（基本条件） | `discoverable` | 题面信息充分、可验证，目标与判定无歧义；规则与线索可从公开现场确定 |
| 修复级（基本条件） | `sound` | 环境、参考解与判分器行为正确一致；沙箱与判分过程无异常 |
| 演化级（质量条件） | `grounded` | 题目真正依赖环境中的真实数据或行为，不能脱离环境完成 |
| 演化级（质量条件） | `no_recipe` | 题面只给必要规则与交付要求，不直接给出操作步骤或完整算法 |
| 演化级（质量条件） | `no_shortcut` | 核心证据无法绕过，不能靠猜测、固定输出或简单绕过通过 |
| 演化级（质量条件） | `dependency` | 需要自主发现线索并关联推理，实际观察影响下一步必要判断（非重复/并列操作） |

决策一致性（由驱动校验）：

- `accept`：六项全部通过；
- `repair`：`discoverable` 或 `sound` 至少一项不通过（修复级缺陷优先）；
- `evolve`：`discoverable` 与 `sound` 均通过，且四项质量检查至少一项不通过；
- `recheck`：仅当试解未通过且六项全部为真（失败原因不明）时可用；最多 **1 次**（`MAX_RECHECKS=1`），会重新启动试解与评审会话，复核后必须收敛为 `repair` / `evolve` / `accept`，不产生新版本。

![图 3 评审决策的优先级](docs/technical-report/figures/03-review.png)

> **图 3** 评审决策的优先级。两项基本条件优先于四项质量条件。六项均通过但试解失败原因仍不清楚时，可让新的试解者和评审者复核同一版本一次。复核后必须给出修复、演化或接受的结论。

### 4.4 有界演化、择优与冻结

- **轮次与版本**：初稿为第 0 轮；`repair` 在同一轮内产生新版本、不消耗演化轮次；`evolve` 把反馈回给出题模型并开启下一轮，初稿后最多 **3 轮**。因此版本数可以超过 4。
- **择优冻结**（`scripts/evolution.py`）：评审接受当前版本，或在第 3 轮仍要求演化时，系统比较历次已评审候选：① 修复级缺陷未通过项数 → ② 演化级缺陷未通过项数 → ③ 总缺陷数；缺陷越少越优先，平局保留较早版本。最佳候选仍有修复级缺陷、修复超限、评审失败或额度耗尽时，系统停止且不冻结（`unusable`）。
- **Final Solver（正式盲解）**：冻结后系统重建所选版本并核对初始快照，再用全新会话只给公开题面与终端进行正式盲解，默认 20 步、最多提交一次。盲解者看不到出题对话、试解轨迹、评审意见与私有判分材料；盲解未通过（`budget` / `rejected`）不会改写冻结状态；`error`/`quota_exhausted` 可保留历史（`blind_history`）单独重试。

### 4.5 结果与 688 题池

技术报告统计了 2026-12-26 建立的两个已结束单类别批次（数字取证、综合任务各 167 题，题号不重叠）：

| 任务类别 | 计划 | 完成过评审 | 触发过演化 | 冻结 | 盲解通过 | 通过数/冻结数 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 数字取证 | 167 | 139 | 86 | 130 | 91 | 70.0% |
| 综合任务 | 167 | 103 | 51 | 90 | 50 | 55.6% |
| **合计** | **334** | **242** | **137** | **220** | **141** | **64.1%** |

按候选版本计：447 次评审决策中 218 次接受、55 次修复、174 次要求演化（38.9%）；另有 22 次复核不重复计入决策。220 个冻结题包中 218 个通过全部六项检查，另 2 个在第 3 轮达到上限并最终从第 3 轮选回第 0 轮版本。正式盲解 141 通过、74 用尽预算、5 提交被拒。两批任务组成与模型配置不同，这些数值描述实际产出，不能单独说明演化对题目难度的影响。

![图 5 评审决策与冻结版本的分布](docs/technical-report/figures/05-results.png)

> **图 5** 评审决策与冻结版本的分布。左图按已评审的候选版本计数，右图按最终冻结的题包计数。橙色分别标出要求演化的决策和选自演化轮次的题包。第 0 轮包含初稿及该轮的修复版本。

目前在库的 **688 个冻结题包**来自 2026-12-24 至 2026-12-28 的多个运行批次（`by_source_run` 见 HF 仓库 `challenges/manifest.json`）：crypto 133、forensics 151、web 124、misc 105、pwn 90、rev 85；离线题 389 / 带服务题 299；`stdio-v2` 670 / `stdio-v1` 18；冻结后盲解历史 passed 430 / budget 211 / rejected 11 / error 1 / 未执行 35。完整题面与元数据见 HF 的 `challenges/index.jsonl`。

---

## 5. SFT 采样、导出与校验

SFT 数据从冻结题包出发，在题包副本上启动新的多角色求解会话（不复用出题或评审对话），再按会话切分、过滤、归类、组级划分和长度筛选导出。

![图 4 一次求解如何生成多条样本](docs/technical-report/figures/04-sampling.png)

> **图 4** 一次求解如何生成多条样本。左侧三个角色只参与下游采样。每段有效对话生成一条样本，同一次尝试的所有样本共用一个整题判定。成功集与失败集按对话合并去重，形成混合集。三套数据沿用相同的来源分组划分训练集和验证集。

### 5.1 题源、模型与角色

- **题源发现**（`scripts/sft_sample.py` 的 `discover_pool`）：扫描 `synth/run-env-v1-*` 的结果，取 `status=passed` 且带 `metadata.json` + `instruction.md` 的冻结题包，按题号去重（同题保留最新运行版本），得到 688 题。采样时复制题包、重建并核对初始快照；题包历史盲解状态只作为 `provenance.blind_status` 保留，不影响抽样资格。
- **模型与客户端**（`scripts/sft_client.py`）：`deepseek-v4.1-flash` 经 opencode 的 OpenAI 兼容流式接口调用；逐调用保存原始请求 JSON 与原始 SSE 响应（raw-first），解析累积的 `content`、`reasoning_content`、`tool_calls` 与 usage（含 opencode 计费字段 `list_cost`/`allowance`）。`StreamClient` 支持多 key 轮换、额度探测与流式超时。
- **三角色求解**（`scripts/sft_engine.py` + `prompts/sft_{goals,planner,worker}.txt`）：
  - `goals`：只读公开题面，用 `set_goals`/`set_constraints` 等目标登记工具登记可验证的最终目标与约束，无终端；
  - `planner`：拆分子任务、生成 worker 任务卡、阅读 worker 回传证据并更新计划，按需通过提交工具调用判分器；
  - `worker`：在解题沙箱终端中操作公开环境、回传证据。
  角色各有独立会话与工具集，消息历史中保留 assistant 的 `reasoning_content` + `tool_calls`（历史省略 reasoning 时从逐调用 SSE 记录补全）。
- **尝试与停止**（`K=3`）：每题最多 3 次顺序独立尝试；整题通过（判分器满分）即停，之前的失败尝试独立保留。首次通过分布：第 1/2/3 次 = 666/6/2。

采样运行 `run-sft-20261228-full688`（full639 + rev49 合并）结果：

| 指标 | 数值 |
| --- | ---: |
| 计划 / 结束题数 | 688 / 688 |
| 任务状态 | passed 674 / failed 13 / error 1 |
| attempt 结果 | passed 674 / rejected 30 / failed 19 / error 1 |
| LLM 调用 | 29,875 |
| tokens | prompt 565,466,579 / completion 28,764,260 / reasoning 15,227,144 / total 594,230,839 |
| 计费（opencode usage） | list_cost $31.05 / allowance $18.63（约 $0.027/题） |

唯一 error 为 `challenge_960236`：worker 在 `/case` 创建符号链接触发快照契约错误（`expected ordinary file`），4 次尝试均确定性失败，默认排除导出（校验用 `--allow-task-errors` 放行，记 1 条 warning）。

### 5.2 样本导出、过滤与归类

`scripts/sft_export.py` 的导出约定：

1. **粒度**：每个有效会话（goals / planner 每轮 / worker）导出一行 `{task_id, tools, messages, provenance}`；`task_id` 形如 `ctf-env1-challenge_900001-a1-goals`、`...-planner-round-1`、`...-worker-...`。
2. **质量过滤**：丢弃没有 ok 记录、空对话、未收尾（`finish_reason=tool_calls`，63 条）、截断/缺工具返回（1 条）以及 `validate_sample` 失败的 6 条（3 条模型幻觉调用未声明的 `todo_write`、3 条 tool_call 参数非法 JSON）。`validate_sample` 还检查声明的工具名、参数合法 JSON、工具调用与返回成对。
3. **归类**：同一次 attempt 的所有会话共享整题判定。
   - `success`：只取该题首次通过的 attempt 的会话（每题一次）；
   - `failed`：保留 rejected / failed / 未提交的 non-infra 尝试会话；
   - `error` 默认排除（`--include-error` 可纳入）；
   - 同一题可同时贡献 success 与 failed 样本；`mixed` = success ∪ failed；
   - 按 `sha256(messages)` 精确去重。
4. **组级划分**：共享任一 `seed_id` / `env_entry_id` / `exemplar_id` 的题用并查集合并成组（传递闭包），按 `seed=42`、`val_frac=0.10` 选验证组，整组进入 train 或 val；三套数据集共用同一划分（262 组，val 29 组）。
5. **64K 长度筛选**（opt-in）：`--max-row-tokens 65536`（默认 0 关闭）。对每条消息的 `content + json.dumps(tool_calls) + reasoning_content` 用正则启发式估计 token（ASCII 单词、1–3 位数字、标点各 1，CJK 字符 1.5；**不含 tools schema**；与真实 tokenizer 约 ±15% 误差）。仅丢弃超限行，不截断不改写，沿用原 train/val 分组，并在 `manifest.json` 的 `length_filter` 记录规则与丢弃数。

64K 筛选版最终统计：

| 数据集 | train | val | 合计 | roles (goals/planner/worker) | reasoning / assistant turns | tool_calls |
| --- | ---: | ---: | ---: | --- | ---: | ---: |
| success | 3985 | 457 | **4442** | 674 / 2019 / 1749 | 21060 / 22914 | 25283 |
| failed | 276 | 14 | **290** | 49 / 141 / 100 | 1414 / 1520 | 1724 |
| mixed | 4261 | 471 | **4732** | 723 / 2160 / 1849 | 22474 / 24434 | 27007 |

- 覆盖 687 道题（`challenge_960236` 无样本）；success 的 goals 行数 674 = 采样通过题数；
- 筛选丢弃：success 120、failed 15、mixed 135 行；未筛选导出为 success 4562（4091/471）、failed 305（289/16）、mixed 4867（4380/487）；
- 估算 token（筛选后，±15%）：success train 52.80M / val 6.44M；failed train 3.44M / val 0.27M；mixed train 56.23M / val 6.71M（未筛选 mixed train 66.75M / val 8.01M）。

### 5.3 独立校验（`scripts/sft_verify.py`）

- **未筛选导出**：`--controls --controls-limit 6 --allow-task-errors` → `ok=true, issues=0, warnings=1`（仅 `challenge_960236`）。对保存的 `/case` 终态用**原始冻结题包**判分器重判 704 个 attempt，674 个 passed 全部复判通过；重建 6 个类别各 1 个源题包（两次确定性构建 + `initial_sha256` 对比 + `check_verifier`）全部通过；校验 724 个 attempt 的 records/submission 一致性，`export_rows=9734`。
- **64K 导出**：`--no-regrade --allow-task-errors` → `ok=true, issues=0, warnings=1`；校验 704 个保存快照摘要（`digest_only=704`）、724 个 attempt、`export_rows=9464`、`export_groups train 233 / val 29`。

校验会检查：plan 与磁盘 tasks 一致、task_result 与 attempt 目录一致、`records.jsonl` 的 raw_request/raw_response/usage/序号完整性、submission 与快照摘要、导出 schema 与消息结构、role/tool 集一致性、outcome 与池映射、精确去重、mixed 与并集一致、组级 train/val 不相交、manifest 计数。

---

## 6. 沙箱、隔离与基础设施

`foundry/` 实现题目运行环境与判分隔离：

- **命名空间隔离**：每个沙箱使用独立的用户、挂载、PID、网络、IPC、UTS 与 cgroup 命名空间（Bubblewrap 0.4.0），清空宿主环境变量、丢弃能力（caps），并启用 seccomp 默认拒绝白名单（`foundry/filter.py`）。
- **只读运行时**：工具链镜像只读挂载，宿主根目录、项目目录、`/proc` 文件系统与外部服务套接字不挂入；选手仅可写自己的 `/case` 与临时目录。运行时镜像的整棵文件树哈希在 `config/runtime.lock.json` 固定，每次创建沙箱对象都会复核。
- **服务题回环隔离**：`foundry/pair.py` 先验证新网络已脱离宿主且仅含 `lo`，再启动各自隔离的服务端与选手端；二者只共享本次尝试的网络，无宿主监听、端口转发或外网路由。只有显式启用私有文件的服务可见只读 `/flag`。
- **判分沙箱**：判分始终使用新的独立只读沙箱，只读挂入选手终态 `/case` 与私有验收脚本；不执行选手文件、不从选手目录导入模块、不读 `/flag`。
- **限额**：默认单步墙钟 10 秒、每进程虚拟地址空间 256 MiB、单文件 16 MiB、单次快照合计 16 MiB；题目可通过 `metadata.runtime` 显式放宽（如 file_mib/memory_mib/snapshot_mib/timeout_seconds）。
- **受限工具链**：GCC 9.4 / binutils 2.34（as、ld、readelf、objdump、nm 等）、GDB 9.2、strace 5.5、Python 3 `-IB`（pyelftools、Capstone、受限 pwntools 4.14.1 模块）。选手终端仅允许跟踪自己启动并请求跟踪的子进程，拒绝 `PTRACE_ATTACH`/`PTRACE_SEIZE`；沙箱无 `/proc`，部分 PIE 断点与依赖进程文件系统的功能受限。
- **适用范围**：本实现共享宿主内核；现有探针覆盖已列举的权限与隔离边界，但不能证明不存在任意内核或工具漏洞。限额按单进程、文件和快照执行，未提供整组内存/磁盘硬配额、虚拟机级隔离或生产多租户防护；终端为命令流接口，暂不支持全屏 PTY。基础设施实测与回归基线见 `evidence/`（`infrastructure.json`、`run.json`、`tests.txt`）。

合成/SFT 采样除本地沙箱外只访问模型 API；SFT 采样输出包含每题的 `tasks/<id>/package/` 拷贝、原始 `records.jsonl`、`events.jsonl`、`submission.json` 与 `state/` 快照，供离线校验与重判。

---

## 7. 仓库结构

```
ctf_foundry/
├── foundry/                 # 核心运行时：沙箱/命名空间、seccomp、运行时锁、题包契约、
│                            # 注册表、Attempt 会话、服务配对、资源限额
├── contracts/               # 冻结契约：三池 schema、题包 PACKAGE.md、提交/判据 schema 等
├── prompts/                 # 合成与 SFT 提示词（Author/Trial/Reviewer/Blind、goals/planner/worker）
├── scripts/
│   ├── synth_env.py         # env-v1 四角色自适应命题驱动（Author→验收→Trial→Review→冻结→盲解）
│   ├── evolution.py         # 评审决策/修复/演化/复核状态机与择优规则
│   ├── synth_client.py      # 合成 LLM 客户端（OpenAI 兼容 + Anthropic Messages、额度门控、审计）
│   ├── sft_client.py        # SFT 流式客户端（raw-first SSE 解析、多 key 轮换与额度）
│   ├── sft_engine.py        # goals/planner/worker 多角色求解引擎
│   ├── sft_sample.py        # 冻结题包发现、pilot/全量采样、并发与断点续跑
│   ├── sft_export.py        # success/failed/mixed 导出、校验、组级划分、64K 长度筛选
│   ├── sft_verify.py        # 采样/导出独立校验：重判、快照摘要、控制题包重建
│   ├── usage_audit.py       # 逐调用 usage/计费审计与聚合
│   ├── progress_monitor.py  # 合成/采样进度与成本监控（含 progress_monitor.html 面板）
│   └── records_ab.py / records_report.py / verify.py / synth_batch.py / ...
├── tests/                   # 单元测试与夹具（test_env_v1.py、test_evolution.py、
│                            # test_registry.py、test_runtime.py、test_progress_monitor.py、...）
├── config/                  # policy、sampling 配置、运行时/工具 wheel 锁
├── evidence/                # 开箱验收、基础设施实测、测试日志与交接轨迹
├── docs/
│   ├── foundry-contract-v1.md      # 原始契约与运行骨架文档
│   └── technical-report/           # 技术报告 PDF、五图（SVG/PDF/PNG）、report.tex、绘图源码
├── templates/               # 策略/提示模板
├── collector-kit-v1.zip     # 三池采集方离线预检包（冻结）
└── Makefile / requirements.lock
```

本地运行产物（`.state/` 注册表与密钥、`synth/` 题包、`sft/` 采样数据与导出）被 `.gitignore` 排除，不随仓库分发；对应的公开数据快照发布在 Hugging Face。

---

## 8. 快速开始

环境要求：Linux x86-64、系统 Python 3.9.5（`/usr/bin/python3`）、`python3-venv`、Bubblewrap 0.4.0、静态 BusyBox、Bash、`unshare`、`prlimit`、`libseccomp.so.2`、GCC、binutils、GDB、strace 等；详见 [docs/foundry-contract-v1.md](docs/foundry-contract-v1.md)。

```bash
# 安装与验收
make setup        # 创建 .venv、安装锁定依赖、下载工具 wheel、准备只读运行时
make tools        # 单独重跑工具下载
make verify       # 离线回归：契约、基线、沙箱、两题重建、三池入库/采样/导出字节核对
make test         # 全部 unittest
```

### 运行 env-v1 四角色合成

```bash
# 示例：单类别 1 题（会访问模型 API，产生费用；密钥文件自备）
.venv/bin/python scripts/synth_env.py \
  --categories misc --per-category 1 \
  --max-evolutions 3 --max-blind-steps 20 \
  --model <model> --base-url <openai-compatible-or-anthropic-base-url> --keys <key-file>
```

常用参数：`--max-evolutions {0..3}`（默认 3）、`--max-repairs 5`、`--max-steps 100`、`--blind-steps 20`、`--verifier {stdio-v1,stdio-v2}`、`--workers N`、`--out synth/run-env-v1-*`。同一 `--out` 可续跑；`--retry-failed` 重试失败任务。`scripts/synth_client.py` 支持 OpenAI 兼容协议与 `/anthropic` 端点的 Anthropic Messages 协议（流式/非流式、`SYNTH_REASONING_EFFORT`/`SYNTH_ANTHROPIC_EFFORT`/`SYNTH_ANTHROPIC_STREAM` opt-in，默认请求体不变）。

### SFT 采样、导出与校验

```bash
# 1) 在全部冻结题包上采样（每题最多 3 次尝试，首次整题通过即停）
.venv/bin/python -u scripts/sft_sample.py \
  --out sft/run-sft-20261228-full688 --all --attempts 3 --workers 16 \
  --seed 20261228 --keys <key-file-1,key-file-2,...> --model deepseek-v4.1-flash

# 2) 导出（未筛选版 / 64K 筛选版）
.venv/bin/python scripts/sft_export.py --run sft/run-sft-20261228-full688 --seed 42
.venv/bin/python scripts/sft_export.py --run sft/run-sft-20261228-full688 \
  --out sft/run-sft-20261228-full688/export_64k --seed 42 --max-row-tokens 65536

# 3) 独立校验（重判 + 控制题包；64K 导出可加 --no-regrade）
.venv/bin/python scripts/sft_verify.py --run sft/run-sft-20261228-full688 \
  --export sft/run-sft-20261228-full688/export_64k --no-regrade --allow-task-errors
```

采样器支持断点续跑（同一 `--out`）、多 key 轮换、额度暂停（`QuotaExhausted` 时打印并退出，重跑续跑）。`--pilot N --per-category M` 可做类别均衡试点，`--task-ids` 可指定子集，`--strip-reasoning-history` 默认关闭（opencode 接受带 `reasoning_content` 的 assistant 历史）。

单测示例（不需要 pytest）：

```bash
.venv/bin/python -m unittest tests.test_progress_monitor tests.test_usage_audit
```

---

## 9. 数据与安全说明

- **不提交密钥**：`.state/`（API key、注册表、监控状态）与 `sft/`（采样数据）被 `.gitignore` 忽略；仓库与 HF 快照均已扫描，不含 API key、GitHub/HF token 或已知密钥值。
- **题包敏感内容**：`challenges/packages/*.tar.gz` 内含参考解、私有参数、判分器源码、正负控制用例和多角色轨迹，**仅用于研究、评测或数据构建**；用于评测模型时只提供 `instruction.md` 与重建后的公开环境。题包中的 flag/token 为合成令牌。
- **三池来源许可**：池条目各自带 `source.group/uri/license`，分发时请保留；环境池资产与题包引用关系可通过 `metadata.provenance` 与 `assets_manifest.jsonl` 追溯。
- **SFT 数据**：消息与推理为模型生成，保留少量失败/错误尝试用于消融；`val` 为来源组级保留集，请勿用于训练；64K 为启发式 token 估计，训练前请按目标模型 tokenizer 复核。
- **统计口径**：技术报告的 334/242/137/220/141 来自两个已结束批次（forensics/misc 各 167）；688 题池覆盖 2026-12-24 至 2026-12-28 的多次运行，两者不是同一集合。SFT 采样统计来自 688 题（674 passed / 13 failed / 1 error）。

## 10. 文档与致谢

- 技术报告：[docs/technical-report/CTF-Foundry-Technical-Report.pdf](docs/technical-report/CTF-Foundry-Technical-Report.pdf)
- 图合订版：[docs/technical-report/CTF-Foundry-Figures.pdf](docs/technical-report/CTF-Foundry-Figures.pdf)
- 可编辑图稿与源码：[docs/technical-report/figures](docs/technical-report/figures)、[report.tex](docs/technical-report/report.tex)、[src](docs/technical-report/src)
- 统计摘要与输入指纹：[docs/technical-report/data/summary.json](docs/technical-report/data/summary.json)
- 原始契约与运行骨架文档：[docs/foundry-contract-v1.md](docs/foundry-contract-v1.md)
- 报告版式参考 Xiaomi LLM-Core 的 MiMo-V2.6 技术报告第 9、11 页；所有图形与数值来自本项目。
