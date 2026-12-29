#!/usr/bin/env python3
"""Wrap a raw LSB-FPGA configuration stream in a Xilinx .bit header.

`dsmc-fw-core fpga unpack wlsbfpga.5.bin` writes the raw configuration stream
(sync word at byte 48; 0xFF padding and RED's version block at the end).
Vivado accepts that file as it is. ISE iMPACT refuses a file without the
.bit header, so this adds one. Nothing in the configuration data changes.

    python3 bin2bit.py wlsbfpga.5.bit wlsbfpga5_impact.bit

(The unpack tool names its raw output .bit although it has no .bit header yet.)

The output is for a JTAG RAM-load only. Never write it to the config flash.
"""
import struct
import sys

DESYNC = bytes.fromhex("300080010000000D")  # CMD register <- DESYNC
NOOP = bytes.fromhex("20000000")
SYNC = bytes.fromhex("AA995566")
IDCODE_HDR = bytes.fromhex("30018001")
XC7K325T = 0x03651093


def field(key: bytes, text: str) -> bytes:
    data = text.encode() + b"\0"
    return key + struct.pack(">H", len(data)) + data


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    raw = open(sys.argv[1], "rb").read()

    if raw.find(SYNC) != 48:
        print("refusing: sync word AA995566 is not at byte 48 (not an unpacked LSB image?)")
        return 1
    p = raw.find(IDCODE_HDR)
    idcode = struct.unpack(">I", raw[p + 4:p + 8])[0] if p >= 0 else None
    if idcode != XC7K325T:
        print(f"refusing: IDCODE {idcode!r} is not XC7K325T (0x{XC7K325T:08x})")
        return 1
    if raw.count(DESYNC) != 1:
        print("refusing: expected exactly one DESYNC command")
        return 1

    # Keep the stream up to the end of the NOOPs after DESYNC. What follows is
    # 0xFF padding plus RED's own version block and trailer at the end of the
    # flash slot; none of it is configuration data.
    end = raw.find(DESYNC) + len(DESYNC)
    while raw[end:end + 4] == NOOP:
        end += 4
    body = raw[:end]

    header = bytes.fromhex("00090ff00ff00ff00ff0000001")
    bit = (
        header
        + field(b"a", "wlsbfpga;UserID=0xFFFFFFFF")
        + field(b"b", "7k325tffg676")
        + field(b"c", "2000/01/01")
        + field(b"d", "00:00:00")
        + b"e" + struct.pack(">I", len(body)) + body
    )
    open(sys.argv[2], "wb").write(bit)
    print(f"wrote {sys.argv[2]}: {len(bit)} bytes ({len(body)} bytes of configuration data)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
