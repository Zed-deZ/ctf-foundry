from pathlib import Path

value = sum([6, 7, 8])
Path("last.txt").write_text(str(value))
print("meter @VERSION@")
