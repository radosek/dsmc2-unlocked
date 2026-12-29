# hy46_probe_readonly.py  --  MicroPython, Waveshare RP2040-Zero
# Protocol reference: Hycon's own Linux sample driver hy46xx_ts.c (GPL v2, (c) Hycon tech Ltd) and Hycon's application notes.
# Independent implementation: only the command bytes are taken from those sources; no code is copied from the driver.
#
# READ-ONLY probe of a Hycon HY4614B touch controller (EDT EP0700M12).
# Dumps the two 256-byte settings blocks (HW 0xFD00, SW 0xFE00) through the
# chip's bootloader so we can look for the I2C slave-address byte.
#
# This script never sends the write-enable (FF 63), erase (FF 91) or
# write-packet (BF) commands. The only bytes it sends are:
#   normal mode : a register number (to read registers A6..B0, BB..)
#   bootloader  : FF 90 (boot version), FF 03 (flash read), FF 62 (checksum)
#
# Wiring (digitizer tail unplugged from the monitor, powered ONLY from 3V3):
#   tail 1, 10  GND   -> GND
#   tail 2      3V3   -> 3V3      (never the 5V pin)
#   tail 3      SCL   -> GP5      + 4.7k pull-up to 3V3
#   tail 5      SDA   -> GP4      + 4.7k pull-up to 3V3
#   tail 7      /RST  -> GP6
#   tail 9      /INT  -> not connected
#
# Run:  mpremote run hy46_probe_readonly.py   (or paste into Thonny and Run)
# Copy the whole printed output back.

from machine import Pin, I2C
import time

SDA_PIN, SCL_PIN, RST_PIN = 4, 5, 6
FREQ = 50_000            # chip is unreliable fast; note allows up to 200 kHz
BOOT_DELAY_MS = 45       # FF 90 must land 20..70 ms after reset goes high
CHUNK = 8                # bytes per flash read (value Hycon's own driver uses)
READ_GAP_MS = 30         # wait between the read command and the read
ADDRS = (0x38, 0x3E)     # 0x38 as supplied; 0x3E once the address has been changed

rst = Pin(RST_PIN, Pin.OUT, value=1)
i2c = I2C(0, sda=Pin(SDA_PIN), scl=Pin(SCL_PIN), freq=FREQ)


def hexs(b):
    return " ".join("%02x" % x for x in b)


def reset(wait_ms):
    rst.value(0)
    time.sleep_ms(10)
    rst.value(1)
    time.sleep_ms(wait_ms)


def reg_read(addr, reg, n):
    i2c.writeto(addr, bytes([reg]))
    return i2c.readfrom(addr, n)


def normal_mode_info(addr):
    reset(1200)
    info = reg_read(addr, 0xA6, 11)          # A6..B0
    name = reg_read(addr, 0xBB, 31)
    print("normal mode @0x%02x  A6..B0 = %s" % (addr, hexs(info)))
    print("  name = %r" % bytes(x for x in name if 32 <= x < 127))
    return info[10]                          # B0 = bootloader version low byte


def enter_boot(addr):
    reset(BOOT_DELAY_MS)
    i2c.writeto(addr, b"\xff\x90")
    time.sleep_ms(5)
    return i2c.readfrom(addr, 2)


def flash_read(addr, start, length):
    out = bytearray()
    for off in range(start, start + length, CHUNK):
        i2c.writeto(addr, bytes([0xFF, 0x03, off >> 8, off & 0xFF, CHUNK]))
        time.sleep_ms(READ_GAP_MS)
        out += i2c.readfrom(addr, CHUNK)
    return bytes(out)


def checksum(addr, start, length):
    i2c.writeto(addr, bytes([0xFF, 0x62, start >> 8, start & 0xFF,
                             length >> 8, length & 0xFF]))
    time.sleep_ms(250)
    return i2c.readfrom(addr, 1)[0]


def dump(label, base, data):
    print("--- %s ---" % label)
    for i in range(0, len(data), 16):
        print("%04x: %s" % (base + i, hexs(data[i:i + 16])))


def main():
    print("HY46 read-only probe, %d Hz" % FREQ)

    # 1. Normal mode sanity check: is the chip there, and what is register B0?
    b0 = None
    for a in ADDRS[:1]:
        try:
            b0 = normal_mode_info(a)
        except OSError as e:
            print("normal mode @0x%02x: no answer (%s)" % (a, e))
    if b0 is None:
        print("STOP: chip not answering in normal mode. Check wiring/pull-ups.")
        return

    # 2. Bootloader entry.
    boot_addr = None
    for a in ADDRS:
        try:
            ver = enter_boot(a)
        except OSError as e:
            print("bootloader @0x%02x: no answer (%s)" % (a, e))
            continue
        print("bootloader @0x%02x  FF 90 -> %s" % (a, hexs(ver)))
        if ver[1] == b0 or ver[0] == b0:
            boot_addr = a
            break
        print("  does not contain B0 value %02x; not trusted" % b0)
    if boot_addr is None:
        print("STOP: bootloader not confirmed. Nothing further sent.")
        reset(1200)
        return

    # 3. Read both settings blocks, twice.
    passes = []
    for n in (1, 2):
        try:
            passes.append(flash_read(boot_addr, 0xFD00, 0x200))
        except OSError as e:
            print("flash read pass %d failed: %s" % (n, e))
            reset(1200)
            return
    same = passes[0] == passes[1]
    print("two passes identical: %s" % same)
    dump("HW block 0xFD00", 0xFD00, passes[0][:0x100])
    dump("SW block 0xFE00", 0xFE00, passes[0][0x100:])
    if not same:
        dump("PASS 2 (differs)", 0xFD00, passes[1])

    # 4. Cross-check with the bootloader's own checksum (read-only command).
    mine = sum(passes[0]) & 0xFF
    try:
        print("my sum FD00+0x200 = %02x" % mine)
        print("chip  FF 62 FD 00 02 00 -> %02x" % checksum(boot_addr, 0xFD00, 0x200))
        print("chip  FF 62 10 00 EF 00 -> %02x  (whole image)" %
              checksum(boot_addr, 0x1000, 0xEF00))
    except OSError as e:
        print("checksum command failed: %s" % e)

    # 5. Candidate address bytes.
    for val in (0x38, 0x70, 0x71):
        hits = [0xFD00 + i for i, x in enumerate(passes[0]) if x == val]
        print("offsets holding %02x: %s" % (val, " ".join("%04x" % h for h in hits) or "none"))

    # 6. Back to normal mode and confirm the chip still runs.
    try:
        normal_mode_info(ADDRS[0])
        print("chip back in normal mode: OK")
    except OSError as e:
        print("after reset, normal mode did not answer: %s" % e)


main()
