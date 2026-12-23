# 展板复原

展板的 /case/display.json 损坏了。根据 /case/readings.jsonl 中的记录重建它，每个站点保留序号 seq 最大的读数。文件应是一个 JSON 对象，键为站点名，值为整数读数。完成后提交 `{"schema_version":1,"answer":"ready"}`。
