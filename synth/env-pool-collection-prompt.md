# CTF Foundry 环境池第二批采集提示词（给 dpsk）

你在 `/data2/junhao/cyberData/ctf_foundry` 工作。本任务只做一件事：**为 environment 池采集、验证并入藏一批新的真实环境条目**。完成后交付入藏报告。不要改 env-v1 出题驱动、题包契约或出题 prompt。

## 0. 背景与当前库存

env-v1 出题驱动每题从 environment 池抽 1 条真实条目，原始字节注入题包 `/case/_env/`，出题模型围绕它构造真环境题。当前库中 environment 池共 **60 条**：

- 按 kind：`material` 40 条，`software` 20 条；全部 `split=train`。
- 按 direction 标签计数：`records 30`、`misc 33`、`forensics 18`、`crypto 11`、`ops 6`、`web 5`、`rev 5`、`pwn 0`。
- 已有 38 个 source group、60 个 id（见 `.state/registry.sqlite` 的 `entries` / `assets` 表，`config/policy.json` 的 `sources` / `probes`）。
- `pwn` 目前为 0，直接导致 pwn 类任务全部 `skipped_no_environment`；`web`、`rev` 也只有 5 条，很快耗尽。

## 1. 目标配额

采集一批**新的、真实的、可离线复现并能在沙箱内通过验证**的环境条目，目标 **40 条**；如果高质量且能通过验证的真实来源确实不足，可接受 **32–39 条**，但不得低于下面的方向下限，也不得为凑数放入低质/重复素材。

- 方向下限（按条目 `directions` 标签计数，允许一条多标签，但至少 30 条的新条目主用途属于以下五类）：
  - `pwn` ≥ 8
  - `web` ≥ 8
  - `rev` ≥ 6
  - `crypto` ≥ 5
  - `forensics` ≥ 5
- kind 下限：新增 `software` ≥ 12 条，`material` ≥ 12 条。
- 多样性：新增条目覆盖 **≥ 22 个互不相同的新 source.group**；同一 source.group ≤ 3 条；同一上游仓库/项目 ≤ 4 条。不要复用现有 60 条的 id、source group、规范化 source URI 或完全相同资产集合。
- 建议每个条目 **2–40 个文件、总大小 ≤ 8 MiB**（契约硬上限是 256 个文件、目录+文件 512、总 16 MiB；不要塞 100+ 小文件，env brief 只有约 6000 字符文件清单预算）。素材应尽量小而信息密度高，模型能在 20 秒单命令超时内用 cat/head/python3 调研。

## 2. 来源与素材红线

- **禁止使用任何 benchmark / 评测基准**：不得采集 benchmark 数据集、评测基准题集、比赛或评测题库，及其打包镜像、子集、改写或衍生数据（例如各类 CTF benchmark、agent/coding/LLM benchmark 等）。环境素材只能来自真实开源软件项目/发布包、规范或标准组织的公开数据、真实数据语料，或开源项目自带的测试夹具/样例；无法确认不是 benchmark 的来源一律弃用，并在报告中记为淘汰候选。
- 只用真实开源项目/公开数据集/标准测试套件的**固定版本**（且不得是 benchmark）：GitHub 40 位 commit、release tag、PyPI 固定版本 wheel/sdist、固定版本发布包。禁止 main/master/latest/分支/浮动范围。
- 来源要有清晰许可（MIT/BSD/Apache-2.0/ISC/CC0/CC-BY/公有领域/GPL 等；与现有条目一致即可），`source.license` 如实填写。不要用许可不明、需要登录、带 DRM、或禁止再分发的素材。
- `source.uri` 必须是唯一的 HTTPS（或 URN）永久地址；不含 query/fragment 作为唯一区分；规范化后不能与库内任何 source 重复。
- 素材内容不得含真实 flag、CTF 题解、答案、writeup、隐藏提示、私有评测材料。容器/二进制、可打印片段、常见编码与 Base64 候选都会被 `public_scan` 扫描，上游测试样例里带 `flag{`/`ctf{`、`flag = ...`、`solution.py`、题解字样等会被硬拒绝；遇到就换素材或换项目。
- 不要从现有 CTF 赛事归档抓题（`.state` 的 seed/exemplar 已覆盖；环境素材应来自软件/测试语料/公共数据）。
- 只做采集与入库；不要在宿主运行候选软件的可疑代码，所有执行都走沙箱。

### 方向建议（自行搜索与筛选，不要照抄具体链接）

- `pwn`：小型 C/Python 解析器、压缩/编码/序列化/虚拟机/字节码/协议栈/数学库或真实测试语料；可用 `gcc` 在沙箱把 C 源码编成可执行文件或对象文件，也可用纯 Python 库的源文件+测试数据。适合“围绕真实解析行为/内存安全面/数据格式构造服务或离线题”。
- `web`：HTTP 头/MIME/Cookie/URL/JWT/JWS/JWK/HTML 解析/路由/模板/签名相关的纯 Python 库、开源项目自带的测试夹具或真实样例语料（非 benchmark；不要已有 `itsdangerous`/`pyjwt`/`rfc3986`/`xmltodict`/`psl` 的同源复用）。
- `rev`：ELF/PE/Mach-O/DEX/WASM/class/固件/字节码等格式的真实测试二进制或解析库；开源小型 CPU/VM/解释器项目；反汇编/格式检查样例。
- `crypto`：公开测试向量（如标准/密码库测试向量）、证书/密钥/DER/PEM/ASN.1/编码样例、小型纯 Python 密码/编码库。不要复用现有 `cpython-test-certificates`/`openssl-test-certs`/`mozilla-ca` 等。
- `forensics`：PDF/图片/音频/压缩包/数据库/日志/磁盘或文件系统镜像/抓包等公开测试语料及解析库；不要复用现有 wireshark/xz/redis/cpython-test 的同源文件。
- 其他（`misc`/`records`/`ops`）可选，但优先级低于上面五类。

## 3. 条目硬约束（contracts/environment.schema.json + 沙箱实测）

每个条目一个目录：`<staging>/<entry_id>/entry.json` 与同级 `assets/`。`entry.json` 结构：

```json
{
  "schema_version": 1,
  "pool": "environment",
  "id": "mat-... 或 sw-...",
  "split": "train",
  "source": {"group": "新组名", "uri": "https://.../blob/<commit>/... 或发布文件URL", "license": "MIT"},
  "directions": ["pwn", "rev"],
  "kind": "software 或 material",
  "software": {"name": "可稳定索引名", "version": "含数字的固定版本/commit"},
  "assets": [{"path": "相对路径", "sha256": "小写64位hex"}],
  "recipe": {
    "profile": "offline-v1",
    "build": [["python3", "-ISB", "..."], ["python3", "-ISB", "..."]],
    "run": ["python3", "-ISB", "artifact"]
  },
  "verification": {"status": "pending"}
}
```

硬约束：

- `id` 全局唯一，模式 `^[a-z0-9][a-z0-9._-]*$`，≤96 字符；沿用 `mat-`/`sw-` 前缀；不要用现有 id。
- `source.group` 是新 key：在 `config/policy.json["sources"]` 中加 `{"split":"train","prefix":"https://.../"}`，HTTPS prefix 必须以 `/` 结尾、不能含 `?`/`#`，并且必须覆盖该组所有条目的 `source.uri` 字符串前缀。新 prefix 不能与任何现有/其他分区 prefix 重叠（入库时会校验 `source outside approved prefix` / `overlapping split policies`）。建议 prefix 固定到 commit/tag 的目录或 releases 文件前缀。
- `source.uri` 属该 group 的 prefix 内；同一规范化 URI 不能与任何已有条目重复。
- `assets/` 下文件清单与 `entry.assets` 必须**恰好**一致：只能普通文件，无符号链接/特殊文件；路径只用 `[A-Za-z0-9_+.-]` 和 `/`，≤240 字符、≤16 层；≤256 文件、目录+文件 ≤512、总大小 ≤16 MiB。资产一律作为数据（0644）进入沙箱，不能靠资产可执行位；可执行文件必须在 `recipe.build` 现场生成。
- `recipe.profile` 固定 `offline-v1`。`build` 是 1–16 个 argv 数组；`run` 是单条 argv。每步在全新沙箱的 `/case` 启动、argv 不经过 shell；沙箱只有 Bash、静态 BusyBox、Python3 标准库（`python3 -ISB`，无 site-packages）、`gcc`/binutils（及基础系统库）。无网络、无宿主路径、无预装 pip 包、无环境变量继承。
- 默认限制：每个步骤**墙钟 10 秒**、虚拟内存 256 MiB、单文件 16 MiB、整包快照 16 MiB。`build` 产物在同一验证流程内跨步骤保留；`run` 必须退出并输出**逐字节稳定**的 stdout（≤4096 字符，非空）。不要依赖时间、随机数、hostname、未排序 set/dict 遍历、绝对路径、不可复现编译元数据（如 `__TIME__`/`__DATE__`、带绝对路径的 debug 信息）；Python 产物用 `py_compile.compile(..., invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH)`。
- `.py`/`.pyc`/C 源码/数据都在 `assets/`；`build` 可以编译生成 `app.pyc`、ELF 二进制或索引/规范化文件。C 编译用固定 argv、相对路径、排序后的源文件列表，确保重复构建字节稳定且 10 秒内完成。
- `material` 与 `software` 都要有“准备/构建 + 运行 + 独立探针验证”的闭环；材料类可像现有 `inspect_material.py` 一样对数据做独立解析/摘要，软件类要真实运行软件行为并让探针复算核心事实，不能只让被测程序自报一个不可核对的字符串。

## 4. Probe（独立探针）字段

入库前先执行 `.venv/bin/python -m foundry check <staging>/<id>/entry.json`，得到 `input_sha256` 和 `status:"checked_only"`。然后在 `config/policy.json["probes"][<id>]` 写入（**先写临时 policy 副本干跑**，见 §5）：

```json
{
  "software": {"name": "...", "version": "..."},
  "input_sha256": "check 输出的 64 位 hex",
  "artifact": "build 后在 /case 中产生的目标制品相对路径",
  "artifact_sha256": "该制品文件字节的 sha256",
  "run_stdout": "recipe.run 的精确 stdout 字符串（含换行）",
  "verify": ["python3", "-ISB", "独立探针脚本或 argv"],
  "verify_stdout": "probe.verify 的精确 stdout 字符串（含换行）"
}
```

- `software` 必须与 entry 中完全一致；`input_sha256` 必须等于 `check` 输出，entry 改任何字段/资产后都要重算。
- `artifact` 必须是 `build` 结束后 `post-build` 快照（相对 `/case`）里的普通文件，且 sha256 精确匹配 `artifact_sha256`；不能是软链接。
- `run_stdout` / `verify_stdout` 都要求非空、≤4096 字符，必须与沙箱 stdout 字节完全一致（末尾换行也算）。
- `verify` 在 `run` 之后、对 post-run 快照以只读方式在新沙箱中执行；应独立从真实资产/产物/输出复算事实（如哈希、结构、计数、校验），不要仅把同一被测程序再调用一遍原样回显。可取现有 60 条的 `inspect_material.py`/`harness.py` 模式作参考，但不要复制其内容/哈希（同 split 单文件可复用但内容集合不能重复，最好全新编写）。
- 强建议：写一个 `/tmp` 临时脚本用 `foundry.sandbox.Sandbox` + `foundry.files.File` 按 `verify_environment` 的顺序（build → 检查 artifact sha → run → readonly verify）实测并采集 `artifact_sha256`/`run_stdout`/`verify_stdout`；再跑第二遍确认产物 sha 与两段 stdout 完全一致。最终以 `foundry ingest` 的正式验证为准。

## 5. 采集、干跑与入库顺序（严格按顺序）

1. **备份**：创建 `archive/env-collect-backup-<UTC时间戳>/`，复制 `config/policy.json`、`.state/registry.sqlite`（如果之后要改 `tests/test_env_v1.py` 也一并备份）。记录备份前 environment 条目数、id 列表与 policy 的 sources/probes 数量。不要打印 `.state/synth-keys.txt` 或任何 API key。
2. **暂存目录**：新建 `synth/env-collect-<UTC时间戳>/`，每条一个子目录 `<id>/entry.json` + `assets/`；再放一个 `candidates.json` 或 `REPORT.md` 记录候选来源与淘汰原因。可另放 `/tmp` 临时脚本，不要把临时文件留进仓库。
3. **逐条预检**：`.venv/bin/python -m foundry check <entry.json>`；失败则修条目或淘汰该候选（记录原因）。同时运行 `.venv/bin/python check.py <entry.json>` 确认采集包预检一致。确保 `public_scan` 通过且 `assets` 清单与目录严格一致。
4. **临时副本干跑**：
   - 复制 `.state/registry.sqlite` 到 `/tmp` 临时库；
   - 复制 `config/policy.json` 到 `/tmp` 临时 policy，并在副本中追加本次所有新 `sources` 与 `probes`；
   - 对每条执行 `.venv/bin/python -m foundry --db <tmp.sqlite> ingest <entry.json> --policy <tmp_policy.json>`，必须全部成功并返回 `receipt`（`status:"verified"`），且新旧条目在临时库中不违反去重/分区规则；
   - 在临时库上做抽样自检：对 `pwn/web/rev/crypto/forensics` 分别用 `Registry.sample("train", {"counts":{"environment":1,"seed":1,"exemplar":1},"directions":[d]}, "collect-check", strict_directions=True)`（可写成 `/tmp` 小脚本）确认能抽到新环境条目且带 `verification`；检查新条目在临时库里的数量、kind/direction 分布满足 §1。
   - 干跑失败就改 recipe/probe/entry（或淘汰候选）后重跑该条；不要把半成品写进真实库。
5. **并发协调**：真实入库的最后一步前，先检查 `pgrep -af "scripts/synth_env.py"`。当前维护方可能正有 env-v1 批量合成在跑；**如果该进程存在，不要修改真实的 `config/policy.json` 与 `.state/registry.sqlite`**——完成 §1–§4 与 §6 的临时库验证/报告后暂停，最终报告里把 `real_ingest_status` 写为 `"pending_synth_env_running"`，并列出待执行的入库命令与临时 policy 路径；维护方会在批量合成结束后再指示入库。若没有该进程，继续第 6 步。
6. **真实入库**（仅在无并发合成进程时）：
   - 更新真实 `config/policy.json`：只**追加**新 `sources` 与 `probes`，不修改/删除任何已有 key；用程序读写 JSON（保持 UTF-8，建议 `ensure_ascii=False` + 2 空格缩进 + 末尾换行；不要重排已有条目内容或丢失已有 key）；写前再次确认旧 `sources`/`probes` 与新文件完全相等（除新增 key）。
   - 逐条执行 `.venv/bin/python -m foundry --db .state/registry.sqlite ingest <entry.json> --policy config/policy.json`，不允许直接手写 SQLite；逐条确认返回 `receipt.status=="verified"` 且 `input_sha256` 与 check 一致。
   - 入库后校验：`PRAGMA integrity_check` 为 ok；旧 60 条的 `id/pool/split/entry/receipt` 与备份前逐字节一致，未被删改（`uses` 若因并发只允许完全不减）；environment 总数 = 旧数 + 成功入库数；按方向统计达到 §1 下限。
   - 若某条在真实库意外失败，不要尝试删除旧条目或重建库；停止并报告失败 id 与错误，保持已成功条目与 policy 一致、可回滚。

## 6. 回归与验收（必须全部通过）

- `.venv/bin/python -m unittest discover -v`：全绿、无 skipped。
- `.venv/bin/python -B scripts/verify.py`：退出码 0，冻结文件与旧题基线全部通过。
- 注意 `tests/test_env_v1.py` 目前有两处依赖“pwn 方向在真实 registry 中无环境条目”的断言：`StrictSamplingTests.test_default_sampling_keeps_legacy_behavior` 与 `test_strict_requires_directions_and_matching_environment`（`sample(..., ["pwn"])` 应报 `insufficient environment entries in split`）。如果新增了 pwn 环境条目导致它们失败，**允许最小修改这两处断言**：改用库里确实没有环境条目的方向（如一个合成方向名）或对临时库副本过滤后用空方向/缺失方向验证同样的 `insufficient environment entries in split` 逻辑，保留对 `legacy` 默认行为、strict 空 directions 报错、seed/exemplar 回退等全部断言；不得删测试、不得弱化其他断言。`CliTests` 使用空临时库，不受影响。改完重跑上述两条命令。
- 不得修改冻结文件：`contracts/README.md`、`contracts/{environment,exemplar,seed,policy,receipt,registered-environment,sampling}.schema.json`、`collector-kit-v1.zip`、`tests/regression-baseline.json`、`tests/packages/challenge_000001..8`、`templates/`、`prompts/`（含 env_agent.txt 与 generator*/solver*）、`foundry/` 全部、`scripts/` 全部、`config/sampling.json`、`config/runtime.lock.json`、`config/tool-wheels.lock`、旧产物 `synth/run-*`、旧 60 条环境记录。不要改 `README.md` 与 `contracts/`。
- 允许改动的只有：新建 `synth/env-collect-<ts>/`、`archive/env-collect-backup-<ts>/`、真实/临时 `config/policy.json`、真实 `.state/registry.sqlite`（仅通过 CLI 入库）、以及必要时最小修改 `tests/test_env_v1.py` 上述两处 pwn 方向假设。
- 不要 `git add -A`、不要 commit、不要 `git reset --hard`/`checkout --`/`clean -fd`/push；不要删除或重建 `.state/registry.sqlite`；不要修改 `.state/synth-keys.txt`；不要在输出中泄露任何 key/token。

## 7. 最终交付报告

写入 `synth/env-collect-<UTC时间戳>/REPORT.md`（并在对话中给出同等摘要），至少包含：

- 备份路径、`real_ingest_status`（`done` / `pending_synth_env_running` / `partial_failed`）。
- 入库前后 environment 计数、kind 分布、direction 分布对比；新增条目数与 source group 数。
- 新条目表格：`id | kind | directions | source.group | source.uri | license | input_sha256 前 12 位 | artifact | artifact_sha256 前 12 位 | 资产数/总字节`。
- 每条一句“它是什么、验证探针核对了什么”（不写题解）。
- 淘汰候选列表（项目/URL + 失败原因：许可/大小/泄漏扫描/非确定性/超时/重复/benchmark 来源等）。
- 临时库干跑结果、真实库完整性校验、`unittest` 与 `scripts/verify.py` 结果摘要。
- `git status --short` 改动文件清单，确认无冻结文件改动。

若某项无法完成（网络不可用、来源许可不可确认、无法在 10 秒/16 MiB 内稳定构建、`public_scan` 拒绝、真实入库被并发合成阻塞），如实报告并停在安全状态，不要用假数据、空壳探针或降低验证标准凑数。
