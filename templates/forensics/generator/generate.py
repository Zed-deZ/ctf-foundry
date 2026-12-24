import hashlib
import json
import re
import struct
import zlib
from pathlib import Path

SECTOR = 128
ENTRY = 32
HEADER = struct.Struct("<8sHHHHHH")
RECORD = struct.Struct("<12sBBHBB6H2x")


def fail(message):
    raise SystemExit(message)


def mask(blob, key, mul):
    return bytes(b ^ ((key + mul * i) & 0xFF) for i, b in enumerate(blob))


def place(image, encoded, sectors):
    blocks = [encoded[i:i + SECTOR] for i in range(0, len(encoded), SECTOR)]
    if len(blocks) > len(sectors):
        fail("payload does not fit sectors")
    for index, sector in enumerate(sectors):
        block = blocks[index] if index < len(blocks) else b""
        start = sector * SECTOR
        image[start:start + SECTOR] = block.ljust(SECTOR, b"\x00")


parameters = json.loads(Path("/payload/parameters.json").read_text())
keys = {"token", "key", "fragments", "magic", "mask_mul"}
if not isinstance(parameters, dict) or set(parameters) != keys:
    fail("bad parameters")
token = parameters["token"]
key = parameters["key"]
fragments = parameters["fragments"]
magic = parameters["magic"]
mask_mul = parameters["mask_mul"]
if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_{}-]{8,64}", token):
    fail("bad token")
if type(key) is not int or not 1 <= key <= 255:
    fail("bad key")
if not isinstance(fragments, list) or not 3 <= len(fragments) <= 4:
    fail("bad fragments")
if (any(type(s) is not int or not 5 <= s <= 30 for s in fragments) or
        len(set(fragments)) != len(fragments)):
    fail("bad fragments")
if not isinstance(magic, str) or not re.fullmatch(r"[A-Z0-9]{4,8}", magic):
    fail("bad magic")
if type(mask_mul) is not int or not 1 <= mask_mul <= 255 or mask_mul % 2 == 0:
    fail("bad mask multiplier")

raw_head = b"toyfs sealed record v1\n" + token.encode("ascii") + b"\n"
filler_size = 320 - len(raw_head)
if filler_size < 64:
    fail("token too long for record layout")
filler = bytearray()
state = hashlib.sha256(b"toyfs:" + bytes([key]) + magic.encode("ascii")
                       + str(mask_mul).encode()).digest()
counter = 0
while len(filler) < filler_size:
    filler.extend(hashlib.sha256(state + str(counter).encode()).digest())
    counter += 1
record = raw_head + bytes(filler[:filler_size])
encoded_sealed = zlib.compress(record, 9)
if len(encoded_sealed) > SECTOR * len(fragments):
    fail("sealed payload does not fit fragments")


def pack_entry(name, flags, key_byte, plain, sectors):
    encoded = zlib.compress(plain, 9)
    if len(encoded) > SECTOR * len(sectors):
        fail("decoy payload does not fit sectors")
    return (name, flags, key_byte, len(encoded), sectors,
            mask(encoded, key_byte, mask_mul))


readme = pack_entry("readme.txt", 1, 0x11,
                    b"toyfs sample volume\nlive records stay readable\n", [2])
notes = pack_entry("notes.txt", 1, 0x22,
                   b"note: sealed.bin was unlinked after export; its sectors were not scrubbed.\n",
                   [3, 4])
sealed = ("sealed.bin", 2, key, len(encoded_sealed), fragments,
          mask(encoded_sealed, key, mask_mul))

total_sectors = max(max(fragments) + 1, 10)
image = bytearray(total_sectors * SECTOR)
header = HEADER.pack(magic.encode("ascii").ljust(8, b"\x00"), 1, SECTOR,
                     total_sectors, 3, 1, 2)
image[0:SECTOR] = header.ljust(SECTOR, b"\x00")
for index, (name, flags, key_byte, size, sectors, masked) in enumerate(
        (readme, notes, sealed)):
    record_bytes = RECORD.pack(name.encode("ascii").ljust(12, b"\x00"), flags, key_byte,
                               size, len(sectors), 0,
                               *(list(sectors) + [0] * (6 - len(sectors))))
    start = SECTOR + index * ENTRY
    image[start:start + ENTRY] = record_bytes
    place(image, masked, sectors)
Path("evidence.img").write_bytes(bytes(image))

template = Path("toyfs.py.in").read_text()
tool = template.replace("__MAGIC__", magic).replace("__MASK_MUL__", str(mask_mul))
if "__MAGIC__" in tool or "__MASK_MUL__" in tool:
    fail("unresolved template placeholder")
Path("toyfs.py").write_text(tool)

audit = (
    "2026-01-01T00:00:00Z toyfs: volume mounted magic=%s sector_bytes=%d\n"
    "2026-01-01T00:00:01Z toyfs: create readme.txt\n"
    "2026-01-01T00:00:02Z toyfs: create notes.txt\n"
    "2026-01-01T00:00:03Z toyfs: create sealed.bin\n"
    "2026-01-01T00:00:04Z toyfs: unlink sealed.bin flags=deleted scrub=skipped\n"
    "2026-01-01T00:00:05Z toyfs: export complete\n" % (magic, SECTOR)
)
Path("audit.log").write_text(audit)
