# crypto 模板（玩具分组 RSA）

对应样例：`tests/packages/challenge_000006`；对应提示词：`prompts/generator-crypto.txt` /
`prompts/solver-crypto.txt`；对应资产模板：
`templates/crypto/environment/assets/rsa.json.in`。

## 目标形态

- 无服务、无 `environment/private/flag`：令牌明文只放在私有的
  `generator/parameters.json` 与 `tests/positive/*.json`，`tests/verify.py` 只保存
  `sha256(token.strip())` 常量。
- `environment/assets/rsa.json.in` 是公开密文 JSON 的模板，占位符
  `__BLOCK_BYTES__`、`__N__`、`__E__`、`__CIPHERTEXT__` 由 `generate.py` 按
  `generator/parameters.json` 填充，输出 `/case/rsa.json`；`reset.sh` 删除模板并固定
  权限，最终 `public_files` 为 `["rsa.json"]`。
- 构造是玩具规模的分组 RSA：令牌 ASCII 字节按 `block_bytes` 切块，末块右侧补零，
  每块作为大端整数做 `pow(m, e, n)`。`p`、`q` 是 1024–65535 的小素数，`n = p*q`
  小于 2^31，可直接试除分解；`e` 与 `(p-1)(q-1)` 互素。
- `generator/parameters.json`：`{"token":"...","p":50021,"q":40009,"e":65537,"block_bytes":3}`。
  `token` 匹配 `[A-Za-z0-9_{}-]{8,64}`；`block_bytes` 取 2 或 3，且必须满足
  `n > 256**block_bytes`；生成器会做素数、互素与加解密回环校验。

## 变体参数

改 `parameters.json` 的 `token`、`p`、`q`、`e`（或 `block_bytes`）即可得到新题；
`generate.py` 会拒绝非素数、不互素、模数过小或回环不一致的参数。新令牌需同步更新
`tests/verify.py` 的摘要、`tests/positive/ready.json`、`tests/negative/wrong-token.json`
与 `solution/evidence.json` 的 `expected`。

## 占位符表

| 占位符 | 样例值 | 含义 |
|---|---|---|
| `@@ID@@` | `challenge_000006` | 题包 ID |
| `@@DIRECTION@@` | `crypto` | 方向标签 |
| `@@PUBLIC_FILES@@` | `["rsa.json"]` | 最终公开文件 JSON 数组 |
| `@@ARTIFACT@@` | `rsa.json` | 公开密文文件名（`generate.py` 固定输出） |
| `@@TOKEN@@` | 见样例 `parameters.json` | 令牌明文（仅私有文件） |
| `@@TOKEN_SHA256@@` | 样例令牌摘要 | `sha256(token.strip())`，写入 `verify.py` 与 `evidence.json` |
| `@@WRONG_TOKEN@@` | 同格式错误令牌 | 负例内容 |
| `@@P_FACTOR@@` | `50021` | 样例私有大素数 `p` |
| `@@Q_FACTOR@@` | `40009` | 样例私有大素数 `q` |
| `@@MODULUS@@` | `2001290189` | 样例 `n = p*q` |
| `@@EXPONENT@@` | `65537` | 样例公钥指数 `e` |
| `@@BLOCK_BYTES@@` | `3` | 每块明文字节数 |
| `@@BLOCK_COUNT@@` | `10` | 样例密文块数 |

## 设计注意

- 不要把令牌以明文、UTF-8 明文或简单 base64 放进公开文件；公开的只有
  `n`/`e`/`block_bytes` 与密文整数数组，`public_scan` 会拒绝 `flag{` 等泄漏。
- 令牌必须能被 `block_bytes` 分块并无损回环：末块补零，解密后 `rstrip(b"\x00")`；
  令牌本身不要含 NUL。
- 每次构建必须字节一致：`generate.py` 只用 `parameters.json` 与模板，不取时间、随机数；
  `public_files` 精确等于最终文件集合。
- 参考解 `solve.sh` 只用 Python 标准库试除分解、计算私钥指数并逐块解密，只把令牌
  写入 `/case/prize.txt`，终端仅打印提交 JSON；不要在命令里使用 `exit`。

## 自验

```bash
.venv/bin/python -m foundry verify tests/packages/challenge_0000XX
.venv/bin/python -m foundry play tests/packages/challenge_0000XX --prompt prompts/solver-crypto.txt
```
