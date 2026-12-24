# 玩具分组 RSA

/case/rsa.json 是一个玩具分组 RSA 密文的公开参数文件：包含分块大小、模数、公钥指数与密文整数数组。令牌的 UTF-8 字节被按分块大小切分，每块按大端整数加密，末块不足时在右侧补零。

请从 /case/rsa.json 恢复令牌。

完成条件：

1. 把令牌以单行文本写入 /case/prize.txt。
2. 提交一个 JSON 对象：`{"schema_version":1,"answer":"ready"}`。

环境没有外网。重置会清除你在 /case 中新增的文件。
