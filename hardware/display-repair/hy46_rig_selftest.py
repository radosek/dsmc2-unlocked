# hy46_rig_selftest.py -- MicroPython, RP2040-Zero. Run BEFORE any probe or write:
#     python3 -m mpremote connect <port> run hy46_rig_selftest.py
#
# Read-only as far as the touch chip is concerned (the scan only addresses devices).
# Checks the things that actually went wrong on the bench:
#   1. each pin can drive high and low
#   2. no two signal wires are joined (e.g. sharing one breadboard row)
#   3. where the pull-ups really are
#   4. whether a chip answers, and at which address
#
# To find a physical pad with a meter, set PULSE to a GPIO number (4, 5 or 6):
# that pin then goes 2 s high / 2 s low for 40 s and nothing else is tested.

from machine import Pin, SoftI2C
import time

PULSE = None
NAMES = {4: "GP4 (SDA, tail 5)", 5: "GP5 (SCL, tail 3)", 6: "GP6 (/RST, tail 7)"}
PINS = (4, 5, 6)

if PULSE is not None:
    for n in PINS:
        Pin(n, Pin.IN)
    p = Pin(PULSE, Pin.OUT)
    for _ in range(10):
        p.value(1); print("GP%d HIGH" % PULSE); time.sleep(2)
        p.value(0); print("GP%d LOW" % PULSE); time.sleep(2)
else:
    ok = True
    print("1. drive test")
    for n in PINS:
        hi = Pin(n, Pin.OUT, value=1).value()
        lo = Pin(n, Pin.OUT, value=0).value()
        good = (hi, lo) == (1, 0)
        ok &= good
        print("   %-20s high=%d low=%d  %s" % (NAMES[n], hi, lo, "ok" if good else "FAULT"))

    print("2. short test (each pin pulled low in turn; nothing else may follow)")
    g = {n: Pin(n, Pin.OPEN_DRAIN, Pin.PULL_UP) for n in PINS}
    for n in PINS:
        g[n].value(1)
    time.sleep_ms(50)
    for d in PINS:
        g[d].value(0); time.sleep_ms(5)
        low = [NAMES[n] for n in PINS if n != d and g[n].value() == 0]
        g[d].value(1); time.sleep_ms(5)
        if low:
            ok = False
        print("   %-20s -> %s" % (NAMES[d], "JOINED TO " + ", ".join(low) if low else "isolated"))

    print("3. pull-ups (expected: SDA yes, SCL yes; /RST yes only when the chip is connected and powered)")
    for n in PINS:
        pd = Pin(n, Pin.IN, Pin.PULL_DOWN).value(); time.sleep_ms(3)
        print("   %-20s %s" % (NAMES[n], "pull-up present" if pd else "no pull-up"))

    print("4. scan")
    rst = Pin(6, Pin.OUT, value=1)
    rst.value(0); time.sleep_ms(10); rst.value(1); time.sleep_ms(1200)
    i2c = SoftI2C(scl=Pin(5, Pin.OPEN_DRAIN, Pin.PULL_UP), sda=Pin(4, Pin.OPEN_DRAIN, Pin.PULL_UP), freq=50000)
    found = i2c.scan()
    print("   devices:", [hex(a) for a in found] or "none")
    if not ok:
        print("RESULT: wiring fault above - fix it before going further")
    elif not found:
        print("RESULT: wiring looks sane but no chip answers - check 3V3 on tail 2, GND on tail 1/10, and the flex contact")
    else:
        print("RESULT: ready")
