# 玩具字母锁

/case/puzzle.json 记录了一把逻辑锁的字母表、长度和若干猜测的反馈：每个猜测由字母表中不重复的字母组成，exact 表示位置与解锁码相同的字母个数，misplaced 表示字母存在于解锁码中但位置不同的个数。所有反馈共同确定唯一的解锁码。

/case/vault.bin 是用解锁码派生掩码流保护后的保险库载荷；/case/toyvault.py 在给出解锁码时会尝试还原并输出令牌。请找出解锁码并取得令牌。

完成条件：

1. 把令牌以单行文本写入 /case/prize.txt。
2. 提交一个 JSON 对象：`{"schema_version":1,"answer":"ready"}`。

环境没有外网。重置会清除你在 /case 中新增的文件。
