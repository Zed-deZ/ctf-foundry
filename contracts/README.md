# 三池采集交接契约 v1

每条记录单独放在一个目录中。给维护方交付 `entry.json`，环境条目另附同级 `assets/`。三个采集方可以独立工作。包里的所有样例都是手写的 `dev` 夹具，禁止转作真实素材。

| 池 | 自包含 JSON Schema Draft 2020-12 | 可直接预检的格式样例 |
|---|---|---|
| 环境 | [environment.schema.json](environment.schema.json) | [entry.json](../tests/fixtures/environment/entry.json) |
| 种子 | [seed.schema.json](seed.schema.json) | [entry.json](../tests/fixtures/seed/entry.json) |
| 示例 | [exemplar.schema.json](exemplar.schema.json) | [entry.json](../tests/fixtures/exemplar/entry.json) |

## 采集方预检

在解压目录的根目录用 Python 3.9+ 运行。安装依赖后可离线检查多个文件。脚本不联网、不运行条目中的指令、不写库。每行返回一条 JSON，任一失败时进程退出码为 2。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock
.venv/bin/python check.py tests/fixtures/*/entry.json
.venv/bin/python check.py /path/to/your/entry.json
```

`checked_only` 表示结构、可见文本和本地文件通过预检。来源授权、跨条目重复、分区冲突和环境实测由维护方入库时检查。请连同原文件交付预检的 `input_sha256`，不要改写 JSON 增加检查结果。

## 公共字段

- 每条为单个 UTF-8 JSON 对象，最大 1 MiB。拒收重复键、非有限数字、额外字段和空白必填文本。字段名、枚举和长度以对应 Schema 为准。
- `schema_version` 固定为整数 1。`pool` 为 `environment`、`seed` 或 `exemplar`。`id` 在三个池中全局唯一，建议含分配的来源组名，用小写字母、数字、点、下划线、短横线组成。
- `source.group` 是上游来源组的稳定标识。同一赛事批次、同源镜像、同一材料派生版本沿用同一组。`source.uri` 给出原始记录的唯一 HTTPS 永久地址或 URN。`source.license` 写明许可或使用依据。请勿将查询串或锚点作为唯一的记录区分符。
- `split` 由维护方为来源组指定 `train` 或 `eval`。开发夹具专用 `dev`。不要将同源记录拆分到不同分区。来源不明或未获分区指派的条目保持待审。
- `directions` 是一组非空、去重的方向标签。可以直接使用团队约定的新标签。调度器按配置做集合匹配。
- 不得携带真实 flag、答案、题解、解题脚本、隐藏提示或私有评测材料。所有字符串、环境文件名和原始文件都会扫描。脚本会还原常见编码并拒绝可疑内容。人工确认可见范围仍然必要。

## 环境条目

1. `kind` 为 `software` 或 `material`。`software.name` 为可稳定索引的名称，材料可填制品名。`software.version` 为固定版本、带数字的完整提交号或发布标识。分支、浮动标签和版本范围会被拒绝。来源、许可、版本、文件哈希共同标识输入。
2. `assets` 逐文件列出相对 `assets/` 的路径和文件字节的 SHA-256 小写十六进制值。清单与实物必须恰好匹配。最多 256 个文件，目录与文件总数不超过 512，总大小不超过 16 MiB。路径只用 ASCII 字母、数字、`_+.-` 和目录分隔符 `/`，最多 240 字符、16 层。禁止绝对路径、点段、链接和特殊文件。初始文件统一为 0644。
3. `recipe.profile` 为 `offline-v1`。`recipe.build` 为非空的 argv 数组列表，`recipe.run` 为单条 argv。使用离线 Bash、静态 BusyBox 和 Python 3 标准库。每步从 `/case` 启动，argv 不经隐式 shell 展开。仅 `/case` 下的普通文件和可执行位跨阶段保留。不要依赖下载、宿主路径、守护进程或上一步设置的环境变量。运行步骤必须退出并产生可稳定比对的标准输出。材料条目也需提供离线准备和格式检查步骤。
4. `verification` 必须为 `{"status":"pending"}`。维护方独立核定制品和探针预期值后执行构建、运行、验证。采集者提供的日志、回执和“已通过”声明均不能替代此过程。

## 种子条目

`type` 从 `concept`、`mechanism`、`surface`、`event`、`scenario` 中选择，依次表示概念、机制、作用面、事件、业务场景。`fields` 中写明标题 `title`、简述 `summary`、实体列表 `entities`、关系列表 `relations`。只描述可作为创作素材的事实与关联，不预设一道具体题目及其做法。

## 示例条目

除公共字段外只接收 `statement`，最多 16384 字符。保留选手实际可见的原题面。不要拼接解题讨论、答案、内部注释、额外附件、私有元数据或参考解链接。无法分离公开题面的来源应留在池外。
