#!/usr/bin/env python3
# Protocol reference: Hycon's own Linux sample driver hy46xx_ts.c (GPL v2, (c) Hycon tech Ltd) and Hycon's application notes.
# Independent implementation: only the command bytes are taken from those sources; no code is copied from the driver.
"""hy46_addr_write.py -- change the I2C address of a Hycon HY4614B (EDT EP0700M12)
by rewriting ONE byte of its SW parameter block through the bootloader.

Runs on a computer (written on macOS; pass --port elsewhere) and drives the RP2040-Zero (MicroPython) through mpremote.
Wiring is the probe wiring: SDA=GP4, SCL=GP5, /RST=GP6, 3V3, GND.

Modes (nothing is written to the chip unless --arm is given):
  (default)        offline. With --backup-file: DRY RUN, prints the exact bytes that would be sent.
  --check          live, READ-ONLY: read HW+SW blocks; with --backup-file, compare with your backup.
  --backup FILE    live, READ-ONLY: read the whole image 0x1000..0xFEFF (~5 min) to FILE,
                   verified against the chip's own checksum.
  --arm            live WRITE: SW block (2 x 128-byte packets), read back, verify, rescan.
                   Requires --backup-file pointing at a verified full backup.
  --to 0x3e        target 7-bit address (default 0x3e). --to 0x38 restores the original.

What this rests on:
  * Flash map, write-enable, packet format, "settings update has no erase step":
    Hycon application note V2.2 section 10.2 and Hycon's Linux sample driver (hy46xx_ts.c).
  * Write address = file offset = read address - 0x1000 (SW block: read 0xFE00, write 0xEE00).
  * Byte +0x15 of the SW block is the slave address in 8-bit form (0x70 = 0x38, 0x7C = 0x3E).
    Proven on one EP0700M12 panel: after the write the chip, and its bootloader, answer at 0x3E.
  * 0x70 -> 0x7C only sets bits and was written without an erase. FF 91 (application erase)
    is never sent by this tool.
  * Tested on one panel (bootloader version 10 0f). The return to 0x38 has not been exercised.
    The tool tries 0x38, 0x3E and the target when entering the bootloader.
"""
import argparse, glob, subprocess, sys, os

ADDR_OFF = 0x15            # offset of the address byte inside the SW block
SW_READ, SW_WRITE = 0xFE00, 0xEE00
HW_READ = 0xFD00
def hexs(b):
    return " ".join("%02x" % x for x in b)

def packets(sw):
    """The two BF packets that rewrite the whole SW block."""
    out = []
    for half in (0, 0x80):
        off = SW_WRITE + half
        out.append(bytes([0xBF, off >> 8, off & 0xFF, 0x00, 0x80]) + sw[half:half + 0x80])
    return out

# ---------------------------------------------------------------- device side
PRELUDE = r'''
from machine import Pin, SoftI2C
import time
rst = Pin(6, Pin.OUT, value=1)
i2c = SoftI2C(scl=Pin(5, Pin.OPEN_DRAIN, Pin.PULL_UP), sda=Pin(4, Pin.OPEN_DRAIN, Pin.PULL_UP), freq=50000)
def hx(b): return "".join("%02x" % x for x in b)
def reset(ms):
    rst.value(0); time.sleep_ms(10); rst.value(1); time.sleep_ms(ms)
def normal_b0(cands):
    reset(1200)
    for a in cands:
        try:
            i2c.writeto(a, b"\xb0"); return i2c.readfrom(a, 1)[0]
        except OSError:
            pass
    return None
def enter_boot(cands):
    b0 = normal_b0(cands)
    if b0 is None:
        print("ERR chip not answering in normal mode (wiring?)"); return None
    for a in cands:
        try:
            reset(45); i2c.writeto(a, b"\xff\x90"); time.sleep_ms(5)
            v = i2c.readfrom(a, 2)
            if b0 in v:
                print("BOOT %02x %s" % (a, hx(v))); return a
        except OSError:
            pass
    print("ERR no bootloader"); return None
def rd(a, start, n):
    out = bytearray()
    for off in range(start, start + n, 8):
        i2c.writeto(a, bytes([0xFF, 0x03, off >> 8, off & 0xFF, 8])); time.sleep_ms(30)
        out += i2c.readfrom(a, 8)
    return bytes(out[:n])
def csum(a, start, n):
    i2c.writeto(a, bytes([0xFF, 0x62, start >> 8, start & 0xFF, n >> 8, n & 0xFF])); time.sleep_ms(250)
    return i2c.readfrom(a, 1)[0]
'''

CHECK = r'''
a = enter_boot(CANDS)
if a is not None:
    print("HW " + hx(rd(a, 0xFD00, 256)))
    print("SW " + hx(rd(a, 0xFE00, 256)))
    print("SUMIMG %02x" % csum(a, 0x1000, 0xEF00))
    reset(1200); print("SCAN " + " ".join("%02x" % x for x in i2c.scan()))
'''

BACKUP = r'''
a = enter_boot(CANDS)
if a is not None:
    for base in range(0x1000, 0xFF00, 0x100):
        print("D %04x %s" % (base, hx(rd(a, base, 256))))
    print("SUMIMG %02x" % csum(a, 0x1000, 0xEF00))
    reset(1200); print("SCAN " + " ".join("%02x" % x for x in i2c.scan()))
'''

WRITE = r'''
a = enter_boot(CANDS)
ok = a is not None
if ok:
    cur = rd(a, 0xFE00, 256)
    print("PRE " + hx(cur))
    bad = [i for i in range(256) if cur[i] != OLD[i] and i != 0x15]
    if bad:
        print("ERR live SW block differs from the backup at %s - nothing written" % bad); ok = False
if ok:
    if rd(a, 0xFD00, 256) != OLD_HW:
        print("ERR live HW block differs from the backup - not the panel this backup came from, nothing written"); ok = False
if ok:
    en = None
    for _ in range(5):
        i2c.writeto(a, b"\xff\x63\x03\x3d\x00\x00"); time.sleep_ms(5)
        en = i2c.readfrom(a, 1)[0]
        if en == 0x3d: break
        time.sleep_ms(10)
    print("WREN %02x" % en)
    if en != 0x3d:
        print("ERR write-enable refused - nothing written"); ok = False
if ok:
    for p in PKTS:
        i2c.writeto(a, p); time.sleep_ms(60)
    print("WROTE")
    print("HW " + hx(rd(a, 0xFD00, 256)))
    print("SW " + hx(rd(a, 0xFE00, 256)))
    print("SUMIMG %02x" % csum(a, 0x1000, 0xEF00))
if a is not None:
    reset(1200); print("SCAN " + " ".join("%02x" % x for x in i2c.scan()))
'''

def run_device(port, body, defs=""):
    code = PRELUDE + defs + body
    r = subprocess.run([sys.executable, "-m", "mpremote", "connect", port, "exec", code],
                       capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit("mpremote failed:\n" + r.stdout + r.stderr)
    out = {}
    for ln in r.stdout.splitlines():
        k, _, v = ln.partition(" ")
        if k == "D":
            addr, _, hx = v.partition(" ")
            out.setdefault("D", {})[int(addr, 16)] = bytes.fromhex(hx)
        else:
            out[k] = v
        if k == "ERR":
            print("device:", ln)
    return out

def find_port():
    p = sorted(glob.glob("/dev/tty.usbmodem*"))
    if not p:
        sys.exit("RP2040 not found (no /dev/tty.usbmodem*). Hold BOOT + replug, reflash MicroPython.")
    return p[0]

def diff(label, got, want):
    d = [(i, got[i], want[i]) for i in range(len(want)) if got[i] != want[i]]
    if not d:
        print("  %s: identical to expected" % label)
    for i, g, w in d:
        print("  %s +0x%02x: chip %02x, expected %02x" % (label, i, g, w))
    return d

def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--to", default="0x3e", help="target 7-bit address (default 0x3e)")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--backup", metavar="FILE")
    ap.add_argument("--arm", action="store_true")
    ap.add_argument("--backup-file", metavar="FILE", help="verified full backup (required for --arm)")
    ap.add_argument("--port")
    a = ap.parse_args()

    target = int(a.to, 0)
    if not 0x08 <= target <= 0x77:
        sys.exit("target must be a valid 7-bit address 0x08..0x77")
    ref_hw = ref_sw = ref_img = None
    if a.backup_file and not a.backup:
        if not os.path.exists(a.backup_file):
            sys.exit("backup file not found: " + a.backup_file)
        img = open(a.backup_file, "rb").read()
        if len(img) != 0xEF00:
            sys.exit("backup file is not a 0xEF00-byte image made by --backup")
        ref_hw, ref_sw, ref_img = img[0xED00:0xEE00], img[0xEE00:0xEF00], sum(img) & 0xFF
        if b"70PE1M00" not in ref_sw:
            if a.arm:
                sys.exit("name string of an EP0700M12 not found in the backup's SW block - "
                         "this tool is only proven on that panel, nothing sent")
            print("WARNING: name string of an EP0700M12 not found in the SW block. Wrong panel? --arm will refuse.")
    cands = "CANDS = (0x38, 0x3e, 0x%02x)\n" % target

    if a.backup:
        port = a.port or find_port()
        print("Reading 0x1000..0xFEFF (read-only, about 5 minutes) ...")
        o = run_device(port, BACKUP, cands)
        img = b"".join(o.get("D", {}).get(b, b"") for b in range(0x1000, 0xFF00, 0x100))
        if len(img) != 0xEF00 or "SUMIMG" not in o:
            sys.exit("backup incomplete (%d bytes) - not saved" % len(img))
        mine, chip = sum(img) & 0xFF, int(o["SUMIMG"], 16)
        print("my sum %02x, chip sum %02x" % (mine, chip))
        if mine != chip:
            sys.exit("checksum mismatch - backup NOT saved, read is not trustworthy")
        open(a.backup, "wb").write(img)
        print("saved %d bytes to %s (file offset 0 = flash 0x91000)" % (len(img), a.backup))
        return

    if a.check:
        port = a.port or find_port()
        o = run_device(port, CHECK, cands)
        if "SW" not in o:
            sys.exit("no data read")
        print("bootloader:", o.get("BOOT"), "| image sum:", o.get("SUMIMG"), "| after reset, scan:", o.get("SCAN"))
        sw = bytes.fromhex(o["SW"])
        print("  SW block +0x15 = %02x  (7-bit address 0x%02x)" % (sw[ADDR_OFF], sw[ADDR_OFF] >> 1))
        if ref_sw is None:
            print("  (give --backup-file FILE to compare both settings blocks with your backup)")
        else:
            diff("HW", bytes.fromhex(o["HW"]), ref_hw)
            diff("SW", sw, ref_sw)
        return

    if ref_sw is None:
        if a.arm:
            sys.exit("--arm needs --backup-file FILE (make it with --backup FILE first)")
        print("Steps (the exact bytes are printed once you pass --backup-file FILE):")
        print("  1. --check                    read-only look at the chip")
        print("  2. --backup FILE              read-only full backup, checksum-verified")
        print("  3. --backup-file FILE         dry run: prints every byte that would be sent")
        print("  4. --arm --backup-file FILE   write byte +0x15 of the SW block, verify, rescan")
        print("never sent: FF 91 (application erase)")
        return
    cur = ref_sw[ADDR_OFF]
    if cur & 1 or not 0x08 <= cur >> 1 <= 0x77:
        sys.exit("byte at +0x15 is %02x, not a plausible 8-bit address - not this layout, stopping" % cur)
    new_sw = bytearray(ref_sw); new_sw[ADDR_OFF] = target << 1; new_sw = bytes(new_sw)
    pk = packets(new_sw)
    delta = (new_sw[ADDR_OFF] - ref_sw[ADDR_OFF]) & 0xFF
    exp_img = (ref_img + delta) & 0xFF

    print("=== plan: 7-bit address 0x%02x -> 0x%02x  (byte 0xFE15: %02x -> %02x) ==="
          % (ref_sw[ADDR_OFF] >> 1, target, ref_sw[ADDR_OFF], new_sw[ADDR_OFF]))
    print("1. /RST low 10 ms, high, wait 45 ms;  write FF 90, read 2   (must contain register B0's value)")
    print("2. read SW and HW blocks; abort unless SW equals the reference apart from +0x15 and HW equals it exactly")
    print("3. write FF 63 03 3D 00 00, read 1                          (expect 3d, else abort)")
    for i, p in enumerate(pk):
        print("%d. write %d bytes: %s | %s ..." % (4 + i, len(p), hexs(p[:5]), hexs(p[5:5 + 24])))
    print("6. read back HW + SW (FF 03), compare byte for byte")
    print("7. FF 62 10 00 EF 00 -> whole-image sum, expect %02x (was %02x)" % (exp_img, ref_img))
    print("8. reset, wait 1.2 s, scan: expect the chip at 0x%02x" % target)
    print("never sent: FF 91 (application erase)")
    print("\nfull packets:")
    for p in pk:
        print("  " + hexs(p))
    print("\nrestore = the same procedure with --to 0x38")

    if not a.arm:
        print("\nDRY RUN - nothing sent. Read-only live check: --check.  Full backup: --backup FILE.")
        return

    if not a.backup_file:
        sys.exit("--arm needs --backup-file FILE (make it with --backup FILE first)")
    if input("\nType WRITE to send this to the chip: ").strip() != "WRITE":
        sys.exit("aborted, nothing sent")

    port = a.port or find_port()
    defs = cands + "OLD = bytes.fromhex('%s')\nOLD_HW = bytes.fromhex('%s')\nPKTS = (%s,)\n" % (
        ref_sw.hex(), ref_hw.hex(), ", ".join("bytes.fromhex('%s')" % p.hex() for p in pk))
    o = run_device(port, WRITE, defs)
    print("bootloader:", o.get("BOOT"), "| write-enable:", o.get("WREN"))
    if "WROTE" not in o:
        print("NOTHING WRITTEN. scan:", o.get("SCAN")); return
    bad = diff("HW", bytes.fromhex(o["HW"]), ref_hw) + diff("SW", bytes.fromhex(o["SW"]), new_sw)
    print("image sum: chip %s, expected %02x" % (o.get("SUMIMG"), exp_img))
    print("after reset, scan:", o.get("SCAN"))
    if bad or int(o.get("SUMIMG", "0"), 16) != exp_img:
        print("\nVERIFY FAILED - do not power-cycle blindly. Restore with:  --arm --to 0x38 --backup-file ...")
    elif ("%02x" % target) in (o.get("SCAN") or "").split():
        print("\nOK: block verified and the chip answers at 0x%02x." % target)
    else:
        print("\nBlock verified but the chip is not at 0x%02x: FE15 may not be the address byte." % target)

if __name__ == "__main__":
    main()
