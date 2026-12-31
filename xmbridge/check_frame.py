"""Verify that the PC can decode the exact bytes emitted by plugin.c."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bridge_client import decode

data = Path(sys.argv[1]).read_bytes()
frame = decode(data, bytes(range(16)))
assert frame.sequence == 1
assert frame.capacity("Hdd1") == (0x100000005 * 4096, 0x100000003 * 4096)
assert frame.capacity("USB0") == (2**36, 0)
assert "C0000001" in frame.errors["Usb1"]
assert "C0000034" in frame.errors["Usb2"]
assert decode(data, bytes(16)) is None
print("C plugin to Python client OK")
