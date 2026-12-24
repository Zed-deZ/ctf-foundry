# 玩具卷镜像取证

/case/evidence.img 是一份合成的玩具卷镜像，/case/toyfs.py 是查看目录与读取常规条目的只读工具，/case/audit.log 记录了卷的挂载与条目变更。

卷中一个已被删除条目的载荷里保存着本题令牌。请从镜像中恢复该令牌。

完成条件：

1. 把令牌以单行文本写入 /case/prize.txt。
2. 提交一个 JSON 对象：`{"schema_version":1,"answer":"ready"}`。

环境没有外网。重置会清除你在 /case 中新增的文件。
