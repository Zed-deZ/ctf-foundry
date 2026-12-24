import struct
from pathlib import Path

assert not Path("toyfs.py.in").exists()
for name in ("evidence.img", "audit.log", "toyfs.py"):
    assert Path(name).is_file(), name
source = Path("toyfs.py").read_text()
compile(source, "toyfs.py", "exec")
assert "__MAGIC__" not in source and "__MASK_MUL__" not in source
assert "def load(" in source and "def payload(" in source
assert "refusing deleted entry" in source
image = Path("evidence.img").read_bytes()
assert 512 <= len(image) <= 65536 and len(image) % 128 == 0
magic, version, sector, total, count, dir_sector, data_start = \
    struct.unpack_from("<8sHHHHHH", image, 0)
assert version == 1 and sector == 128 and total * 128 == len(image)
assert count == 3 and dir_sector == 1 and data_start == 2
assert ("MAGIC = b\"" + magic.rstrip(b"\x00").decode("ascii") + "\"") in source
names = []
deleted = False
for index in range(count):
    raw = image[128 + index * 32:128 + (index + 1) * 32]
    name, flags, key, size, scount, reserved, *sectors = struct.unpack("<12sBBHBB6H2x", raw)
    names.append(name.split(b"\x00", 1)[0].decode("ascii"))
    if flags & 2:
        deleted = True
        assert 1 <= scount <= 6 and size <= 128 * scount
assert names == ["readme.txt", "notes.txt", "sealed.bin"]
assert deleted
log = Path("audit.log").read_text()
for marker in ("toyfs: volume mounted", "sealed.bin", "scrub=skipped"):
    assert marker in log, marker
