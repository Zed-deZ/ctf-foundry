# web 模板（玩具金库）

对应样例：`tests/packages/challenge_000005`；对应提示词：`prompts/generator-web.txt` /
`prompts/solver-web.txt`。

## 目标形态

- `environment/assets/vaultd.py.in` 是标准库 HTTP 玩具服务模板（`http.server`、`sqlite3`、
  `secrets`、`urllib.parse`），渲染后直接作为可执行脚本 `vaultd`（`#!/usr/bin/python3`，
  0755）并列入 `public_files`——服务可执行文件必须是公开文件，因此本题是白盒源码审计型
  web 玩具。服务只监听 `127.0.0.1:<port>`、不联网、不写文件、不起子进程，HTTP/1.0
  逐请求关闭，能接受空连接后继续服务。
- 路由与缺陷：`GET /` 欢迎文本；`GET /robots.txt` 指向 `/internal/` 与受保护路径；
  `GET /internal/server.py.bak` 返回自身源码；`GET /<login_path>` 提示表单；
  `POST /<login_path>` 把 `username`/`password` 用 `%` 拼接进内存 SQLite 查询，用户名
  `admin' --` 可注释口令条件返回 admin 角色并下发会话 Cookie；`GET /<admin_path>` 仅对
  admin 会话读取 `/flag` 并返回 `TOKEN <令牌>`，其余 403。内置 `guest/guest` 会话只有
  guest 角色。
- `generator/parameters.json`：
  `{"admin_user":"admin","admin_path":"vault","login_path":"login","cookie_name":"sid"}`；
  `generate.py` 校验占位符取值后渲染 `vaultd` 并 `chmod 755`；`reset.sh` 删除
  `vaultd.py.in`，最终 `public_files` 为 `["vaultd"]`。

## 需要按新实例替换的占位符（`solution/solve.sh.tmpl`）

| 占位符 | 样例值 | 含义 |
|---|---|---|
| `@@PORT@@` | `23615` | `metadata.service.port` 与题面端口 |
| `@@LOGIN_PATH@@` | `login` | 登录 POST 路径（不含前导 `/`） |
| `@@ADMIN_PATH@@` | `vault` | 读取 `/flag` 的受保护 GET 路径 |
| `@@INJECTION_USERNAME@@` | `admin' --` | SQL 注释绕过载荷的用户名部分 |

模板中的其他占位符（`@@ID@@`、`@@EXECUTABLE@@`、`@@EXECUTABLE_SHA256@@`、
`@@TOKEN@@`、`@@TOKEN_SHA256@@`、`@@WRONG_TOKEN@@`）见上级总览。

## 设计注意

- 源码会公开给选手，不要在源码、题面或响应里写入令牌明文或解法说明；源码中只出现
  `/flag` 路径与 `token` 变量名。
- 服务只读根挂载中具备 `/usr/bin/python3`（`usr`/`lib`/`lib64`/`etc` 只读绑定）与
  `/flag`；不要依赖 `/proc`、网络外联或可写系统目录。
- 就绪探测是空 TCP 连接后立即关闭，`http.server` 会静默关闭该连接并继续 `serve_forever`，
  不要用会因空请求退出的自定义服务器循环。
- 会话保存在进程内存（重启即失效），`solve.sh` 需在同一脚本内完成登录、带 Cookie 请求
  与写 `/case/prize.txt`，且不把令牌打印到终端。

## 自验

```bash
.venv/bin/python -m foundry verify tests/packages/challenge_0000XX
.venv/bin/python -m foundry play tests/packages/challenge_0000XX --prompt prompts/solver-web.txt
```
