"""Verify the plugin layout and create the two empty v1 protocol files."""

import hashlib
import struct
import sys
from pathlib import Path


def validate(plugin, base):
    magic, flags, offset, _, security, count = struct.unpack_from(">4s5I", plugin)
    if (
        magic != b"XEX2"
        or flags != 10
        or not 24 + count * 8 <= security < offset < len(plugin)
    ):
        raise ValueError("Not a system DLL")
    fields = dict(struct.iter_unpack(">II", plugin[24 : 24 + count * 8]))
    entry = fields[0x00010100]
    image_size = struct.unpack_from(">I", plugin, security + 4)[0]
    if (
        fields[0x00010201] != base
        or not base <= entry < base + image_size <= 0x91680000
    ):
        raise ValueError("Image outside expected base range")
    if not 0x91429000 <= base or base & 4095 or image_size > 0x20000:
        raise ValueError("Unexpected plugin size or alignment")
    return entry, image_size


def prepare(folder, base):
    plugin = (folder / "XMBridge.xex").read_bytes()
    entry, image_size = validate(plugin, base)
    (folder / "request.bin").write_bytes(b"XMQ1" + bytes(16))
    (folder / "status.bin").write_bytes(b"XMR1" + bytes(132))
    print(f"XMBridge · base {base:#x} · entry {entry:#x} · image {image_size} bytes")
    print("XMBridge.xex SHA-256", hashlib.sha256(plugin).hexdigest())


if __name__ == "__main__":
    prepare(Path(sys.argv[1]), int(sys.argv[2], 0))
