"""SystemBus._find_device: the per-page lookup must return what a linear scan of the device table
in registration order returns, for every address (overlaps, page edges, re-registration)."""
import random

from emulator.core.bus import Device, SystemBus
from emulator.core.cpu import ArmCpu


def _linear(bus, address):
    for base, (size, dev) in bus.devices.items():
        if base <= address < base + size:
            return (address - base, dev)
    return None


def test_page_lookup_matches_linear_scan():
    bus = SystemBus(ArmCpu())
    devs = [Device() for _ in range(6)]
    bus.register_device(0x48000000, 0x2000, devs[0])          # spans two pages
    bus.register_device(0x48001800, 0x100, devs[1])           # overlaps devs[0]: devs[0] wins
    bus.register_device(0x48003FF0, 0x20, devs[2])            # crosses a page boundary
    bus.register_device(0x49000000, 0x10, devs[3])
    probes = [0x47FFFFFF, 0x48000000, 0x48001800, 0x48001FFF, 0x48002000, 0x48003FEF, 0x48003FF0,
              0x48004000, 0x4800400F, 0x48004010, 0x49000000, 0x4900000F, 0x49000010]
    rnd = random.Random(7)
    probes += [rnd.randrange(0x47FF0000, 0x49010000) for _ in range(5000)]
    for a in probes:
        assert bus._find_device(a) == _linear(bus, a), hex(a)
    # re-registering a base replaces its device but keeps its position, and the cache follows
    bus.register_device(0x48000000, 0x1000, devs[4])
    bus.register_device(0x48001000, 0x1000, devs[5])
    for a in probes:
        assert bus._find_device(a) == _linear(bus, a), hex(a)
