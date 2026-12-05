"""
Native accelerator shim (``emulator/native/busfast.c``) — equivalence tests.

The shim replaces the Python scheduler idle-wake hook with a C callback (same logic: pending
IRQ flag mirrored from OmapIntc, IRQ vector mirrored from ArmCpu, in-place exception delivery).
These tests pin the two properties that matter:

* the boot result is identical with and without the shim (two processes, ``--json`` compared with
  the same ``--expect`` rules the relink work uses), and
* the NAND byte queue that replaced ``deque`` in ``OmapGpmc`` keeps deque semantics exactly.

They skip cleanly when the machine has no C compiler (``native.get()`` returns None) or when the
RED firmware image is not staged.
"""

import collections
import json
import os
import subprocess
import sys

import pytest

from emulator.core import native
from emulator.devices.gpmc import NandByteQueue

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_FW_IMAGE = os.path.join(
    _REPO_ROOT, "firmware_store", "unpacked", "scarlet_w_7_4_1", "slot", "dsmc_program.mem")
FIRMWARE_PRESENT = os.path.exists(_FW_IMAGE)

requires_firmware = pytest.mark.skipif(
    not FIRMWARE_PRESENT, reason="requires the staged RED DSMC2 firmware image")
requires_native = pytest.mark.skipif(
    native.get() is None, reason="no native shim on this machine (no C compiler)")


def test_nand_byte_queue_matches_deque():
    """NandByteQueue must behave like the deque[int] it replaced, including short drains."""
    ref = collections.deque()
    q = NandByteQueue()

    state = 0x1234
    for step in range(5000):
        state = (state * 1103515245 + 12345) & 0x7FFFFFFF
        op = state % 4
        if op == 0:
            bites = bytes(((state >> 8) + i) & 0xFF for i in range(state % 37))
            ref.extend(bites)
            q.extend(bites)
        elif op == 1:
            value = (state >> 4) & 0xFF
            ref.append(value)
            q.append(value)
        elif op == 2:
            assert bool(q) == bool(ref)
            assert len(q) == len(ref)
            if ref:
                assert q.popleft() == ref.popleft()
        else:
            n = state % 2112
            want = bytes(ref.popleft() for _ in range(min(n, len(ref))))
            assert q.take(n) == want

    assert len(q) == len(ref)
    assert q.take(len(ref) + 10) == bytes(ref)


def test_native_shim_status_or_unavailable():
    """Either the shim loads, or the pure-Python path is active — never a broken import."""
    lib = native.get()
    if lib is None:
        assert "unavailable" in native.describe()
    else:
        assert "loaded" in native.describe()


@requires_firmware
@requires_native
def test_idle_wake_hook_is_native():
    from emulator.camera import Dsmc2Camera

    cam = Dsmc2Camera(_REPO_ROOT)
    assert cam.idle_wake_backend == "native"
    assert native.active().idle_installed(cam.cpu)
    cam.fast_idle = True              # must not raise; pushes the flag into the shim
    cam.stop()


@requires_native
def test_c_idle_hook_injects_irq_and_honours_fast_idle():
    """The C hook body itself: in-place IRQ delivery, masked-IRQ no-op, fast-idle stop."""
    import struct

    import unicorn
    import unicorn.arm_const as arm

    lib = native.get()
    if lib is None:
        pytest.skip("no native shim")

    def engine(pc=0x10000, cpsr=0x13):
        uc = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_ARM)
        uc.mem_map(0x10000, 0x1000)   # idle loop: b .
        uc.mem_map(0x20000, 0x1000)   # IRQ handler: mov r0,#1 ; b .
        uc.mem_map(0x30000, 0x1000)   # exec-list pointer cell (0 = no runnable thread)
        uc.mem_write(0x10000, struct.pack("<I", 0xEAFFFFFE))
        uc.mem_write(0x20000, struct.pack("<II", 0xE3A00001, 0xEAFFFFFE))
        uc.mem_write(0x30000, struct.pack("<I", 0))
        uc.reg_write(arm.UC_ARM_REG_PC, pc)
        uc.reg_write(arm.UC_ARM_REG_CPSR, cpsr)
        return uc

    # pending IRQ + IRQs enabled -> exception taken, PC lands in the handler
    uc = engine()
    assert lib.install_idle_hook(uc, 0x10000, 0x30000, 0x20000, False)
    lib.set_irq_pending(uc, True)
    uc.emu_start(0x10000, 0, count=200)
    assert uc.reg_read(arm.UC_ARM_REG_PC) == 0x20004
    assert uc.reg_read(arm.UC_ARM_REG_R0) == 1
    assert lib.idle_hits(uc) >= 1
    lib.remove_idle_hook(uc)

    # pending IRQ but IRQs masked -> no delivery
    uc = engine(cpsr=0x13 | 0x80)
    assert lib.install_idle_hook(uc, 0x10000, 0x30000, 0x20000, False)
    lib.set_irq_pending(uc, True)
    uc.emu_start(0x10000, 0, count=200)
    assert uc.reg_read(arm.UC_ARM_REG_PC) == 0x10000
    lib.remove_idle_hook(uc)

    # no pending IRQ + fast idle + no runnable thread -> slice stops at the idle loop
    uc = engine()
    assert lib.install_idle_hook(uc, 0x10000, 0x30000, 0x20000, True)
    lib.set_irq_pending(uc, False)
    uc.emu_start(0x10000, 0, count=1_000_000)
    assert uc.reg_read(arm.UC_ARM_REG_PC) == 0x10000
    assert lib.idle_hits(uc) >= 1
    lib.remove_idle_hook(uc)


def test_idle_wake_hook_is_python_without_shim():
    """VBRAIN_NO_NATIVE=1 in a child process must select the Python hook."""
    script = (
        "import json\n"
        "from emulator.camera import Dsmc2Camera\n"
        "from emulator.core import native\n"
        "cam = Dsmc2Camera('.')\n"
        "print('BACKEND ' + json.dumps({'backend': cam.idle_wake_backend,"
        " 'native': native.available()}))\n"
    )
    out = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                         cwd=_REPO_ROOT, env=dict(os.environ, VBRAIN_NO_NATIVE="1"))
    line = [ln for ln in out.stdout.splitlines() if ln.startswith("BACKEND ")]
    assert line, out.stdout + out.stderr
    info = json.loads(line[-1][8:])
    assert info == {"backend": "python", "native": False}


@requires_firmware
@requires_native
def test_boot_identical_with_and_without_shim():
    """Same image, same budget: every thread/PC/SP must match the pure-Python run."""
    from emulator.cli import compare_boot

    budget = "5000000"
    cmd = [sys.executable, "-m", "emulator.cli", "boot", "-f", _FW_IMAGE, "-n", budget, "--json"]
    python_run = subprocess.run(cmd, capture_output=True, text=True, cwd=_REPO_ROOT,
                                env=dict(os.environ, VBRAIN_NO_NATIVE="1"))
    assert python_run.returncode == 0, python_run.stdout + python_run.stderr
    reference = _boot_json(python_run.stdout)

    native_run = subprocess.run(cmd, capture_output=True, text=True, cwd=_REPO_ROOT)
    assert native_run.returncode == 0, native_run.stdout + native_run.stderr
    assert '"idle_wake_hook": "native"' in native_run.stdout
    result = _boot_json(native_run.stdout)

    assert compare_boot(result, reference) == []


def _boot_json(stdout: str) -> dict:
    """The JSON object printed after the log lines (same rule as cli.load_boot_json)."""
    return json.loads(stdout[stdout.index("{\n"):])
