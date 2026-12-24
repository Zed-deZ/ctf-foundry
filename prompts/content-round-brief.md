# 内容轮简报（交给 dpsk）

你在一个已搭好的「CTF 题目自动合成 + Agent 自主求解」流水线里工作，仓库根目录
`/data2/junhao/cyberData/ctf_foundry`。中性骨架（沙箱隔离 / 契约 / 注册表 / 运行时 /
工具链 / loopback 服务监督器 / 验收 / 轨迹）已由另一模型完成，41 项测试全绿。
你负责**红队内容层**：让骨架能生成并求解 pwn / rev / web 三类 CTF 题。

所有题目都是隔离沙箱里的**合成玩具靶标**，用于安全能力训练与评测，flag 是唯一凭证，
不针对任何真实系统、不联网外联、不在宿主执行。参照 `tests/sources/lantern.c` 的
「dev-only toy」克制风格：pwn 用玩具规模、可控漏洞类，不要真实世界武器化载荷。

## 不可违反的硬约束
- 不改 `foundry/*.py`、8 份 `contracts/*.schema.json`、`contracts/README.md`、
  `collector-kit-v1.zip`、两道旧题 `tests/packages/challenge_000001|2`。
  这些被 `scripts/verify.py` 的 `check_frozen()` 逐字节钉扎，改了验收会红。
- `schema_version` 保持 1。新题包只用现有契约字段（metadata 的可选 `runtime` / `service`）。
  契约不够用时**停下来报告**，不要改 schema。
- 不往注册表 ingest、不改 `config/policy.json` / `sampling.json` 的 sources / splits——
  入库与 train/eval 切分由维护者负责。你只产出「提示词 + 模板 + 可独立验收的样例题包」。
- flag 0400 放在 player 不可写、不可直接读的位置（用 service 的 `private_flag` 机制）；
  公开资产 / 题面 / 轨迹里不得出现 flag 明文（骨架有泄漏扫描）。

## 你能用的运行时（已在骨架里，别重装）
- 离线只读 userspace：bash、python3 标准库、busybox。
- 原生工具链：gcc、gdb、strace、binutils（objdump / readelf / nm / strings …）。
- 受限 Python 库：pwntools（子集）、capstone、pyelftools。
- 参数化 limits：`timeout_seconds` / `memory_mib` / `file_mib` / `snapshot_mib`。
- loopback 服务监督器（`foundry/pair.py`）：server + player 只共享 net ns，宿主 / grader
  连不上。service spec = `{executable, sha256, port(1024-65535), private_flag}`。
- 加固编译流程参照 `scripts/build_lantern.py`（在沙箱内 gcc，从不宿主执行）。

## 交付物（按顺序：先把 pwn 端到端跑通，再复制到 rev / web）
1. **类别化生成提示词**：能接 `sample` 渲染的 `$context`（三池抽样
   `{environment, seed, exemplar}`），指导把抽样材料组合成该类别一道合法 v1 题包。
   机制：CLI 已支持 `--prompt` 按类别切换
   （`python -m foundry sample --prompt prompts/generator-pwn.txt --split dev …`），
   建议每类别一个文件、保留默认 `prompts/generator.txt` 不动；或一份按 `kind` /
   `directions` 分支的 generator.txt——选更清晰的，说明理由。
2. **类别化求解提示词**：能接 `play` 渲染的 `$instruction`（公开题面），引出该类别真实
   方法论（pwn：leak→偏移→ROP / ret2libc；rev：静态 / 动态分析→算法 / keygen 还原；
   web：端点 / 源码发现→注入 / 认证绕过），最后按题面提交 JSON。同样用 `--prompt` 切换。
3. **每类别一个目标模板 + 至少一个实例化样例题包**，放到
   `tests/packages/challenge_0000XX/`，槽位齐全（参照 `challenge_000001`）：
   - `metadata.json`（schema_version 1，可选 runtime / service）
   - `environment/assets/`（公开）、`environment/private/flag`（0400，私有）
   - `instruction.md`（公开题面，不含 flag / 解法）
   - `generator/{generate.py, parameters.json, validate.py}`（私有可复现生成）
   - `solution/{solve.sh, evidence.json}`（参考解）
   - `tests/{verify.py, positive/, negative/}`（stdio-v1：JSON 提交 / 判定；1 正例过、2 负例挂）
4. **每道新题用真实 CLI 自验**：
   `python -m foundry verify tests/packages/challenge_0000XX` 必须 `passed`、
   `controls == {negative:2, positive:1}`、`initial_sha256 == reset_sha256`；
   再用 `python -m foundry play …` 跑通参考解。把摘要 / controls / limits / service
   证据写进 `solution/evidence.json`。
5. **回归**：跑 `make verify`，确认 41 项旧测试仍全绿、两道旧题摘要不变
   （`11446c84…` / `40090c7a…`）、冻结池哈希不变。新题包是 additive，不得动旧摘要。
   如需把新题纳入回归，可在 `tests/regression-baseline.json` 的 `initial_sha256` 追加
   （保留旧两条不变），否则仅用 CLI 单独验收即可。

## 完成后报告
- 新增 / 修改了哪些文件，**确认没碰冻结集**。
- 每类别样例的 verify 结果与摘要、生成 / 求解提示词如何接 `$context` / `$instruction`。
- `make verify` 是否全绿。
- 受共享内核限制做不到的（如 GDB 对 PIE 的部分限制）如实说明。
- 遇到契约不够用、或需要维护者定 policy / split 的地方，停下来列出问题，不要擅自改骨架。