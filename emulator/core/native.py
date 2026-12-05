"""
Loader for the optional native acceleration shim (``emulator/native/busfast.c``).

Three tiers, in order:

1. a prebuilt binary shipped in ``emulator/native/prebuilt/<sys>-<machine>/``
   (drop one there to support machines without a compiler);
2. a one-time compile of ``busfast.c`` into a cache directory, keyed by the source
   hash and platform, using whatever C compiler the machine has;
3. nothing — every caller keeps its pure-Python path.

The shim links against nothing: Python hands it the Unicorn entry points from the
already-loaded ``libunicorn``, so the build line is a bare ``cc -O2 -shared``.
Set ``VBRAIN_NO_NATIVE=1`` to force the pure-Python path (the equivalence tests use
it to boot the same image with and without the shim).
"""

import ctypes
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from typing import Optional

_HERE = os.path.dirname(os.path.abspath(__file__))
_SOURCE = os.path.join(os.path.dirname(_HERE), "native", "busfast.c")
_PREBUILT = os.path.join(os.path.dirname(_HERE), "native", "prebuilt")

_lib: Optional["_Shim"] = None
_loaded = False


class _Shim:
    """ctypes binding for the loaded shim. Each installed hook is an opaque handle owned by the C
    side (its own state: vector, exec-list cell, fast-idle flag, pending bit, hit count); Python
    only maps engine pointer -> handle so a camera can drive its own hook."""

    def __init__(self, dll: ctypes.CDLL):
        self.dll = dll
        self._bound = False
        self._handles = {}      # uc_engine pointer -> opaque hook handle from the shim

    def _bind(self) -> bool:
        if self._bound:
            return True
        import unicorn.arm_const as arm
        from unicorn.unicorn_py3 import unicorn as upl

        uclib = upl.uclib
        d = self.dll
        d.bf_init.restype = ctypes.c_int
        d.bf_init.argtypes = [ctypes.c_void_p] * 6 + [ctypes.c_int] * 4 + [ctypes.c_uint]
        ok = d.bf_init(
            ctypes.cast(uclib.uc_hook_add, ctypes.c_void_p),
            ctypes.cast(uclib.uc_hook_del, ctypes.c_void_p),
            ctypes.cast(uclib.uc_reg_read, ctypes.c_void_p),
            ctypes.cast(uclib.uc_reg_write, ctypes.c_void_p),
            ctypes.cast(uclib.uc_mem_read, ctypes.c_void_p),
            ctypes.cast(uclib.uc_emu_stop, ctypes.c_void_p),
            arm.UC_ARM_REG_PC, arm.UC_ARM_REG_LR, arm.UC_ARM_REG_CPSR, arm.UC_ARM_REG_SPSR,
            0x12,  # ArmCpu.MODE_IRQ
        )
        if not ok:
            return False
        d.bf_install_idle.restype = ctypes.c_void_p
        d.bf_install_idle.argtypes = [ctypes.c_void_p, ctypes.c_ulonglong, ctypes.c_ulonglong,
                                      ctypes.c_ulonglong, ctypes.c_int]
        d.bf_idle_config.argtypes = [ctypes.c_void_p, ctypes.c_ulonglong, ctypes.c_ulonglong,
                                     ctypes.c_int]
        d.bf_idle_remove.argtypes = [ctypes.c_void_p]
        d.bf_set_irq_pending.argtypes = [ctypes.c_void_p, ctypes.c_int]
        d.bf_idle_hits.restype = ctypes.c_ulonglong
        d.bf_idle_hits.argtypes = [ctypes.c_void_p]
        d.bf_idle_installed.restype = ctypes.c_int
        d.bf_idle_installed.argtypes = [ctypes.c_void_p]
        self._bound = True
        return True

    @staticmethod
    def _uc(cpu):
        """The uc_engine pointer for an ArmCpu (``.mu``) or a bare ``unicorn.Uc``."""
        mu = getattr(cpu, "mu", cpu)
        return ctypes.c_void_p(mu._uch.value)

    # --- idle-wake hook -----------------------------------------------------
    def _handle(self, cpu):
        return self._handles.get(self._uc(cpu).value)

    def install_idle_hook(self, cpu, idle_addr: int, exec_ptr_addr: int, irq_vector: int,
                          fast_idle: bool) -> bool:
        if not self._bind():
            return False
        key = self._uc(cpu).value
        if key in self._handles:              # re-install on this engine: drop the old hook first
            self.dll.bf_idle_remove(self._handles.pop(key))
        handle = self.dll.bf_install_idle(self._uc(cpu), idle_addr, exec_ptr_addr, irq_vector,
                                          1 if fast_idle else 0)
        if not handle:
            return False
        self._handles[key] = handle
        return True

    def idle_config(self, cpu, exec_ptr_addr: int, irq_vector: int, fast_idle: bool):
        handle = self._handle(cpu)
        if handle:
            self.dll.bf_idle_config(handle, exec_ptr_addr, irq_vector, 1 if fast_idle else 0)

    def remove_idle_hook(self, cpu):
        handle = self._handles.pop(self._uc(cpu).value, None)
        if handle:
            self.dll.bf_idle_remove(handle)

    def set_irq_pending(self, cpu, pending: bool):
        handle = self._handle(cpu)
        if handle:
            self.dll.bf_set_irq_pending(handle, 1 if pending else 0)

    def idle_hits(self, cpu) -> int:
        handle = self._handle(cpu)
        return int(self.dll.bf_idle_hits(handle)) if handle else 0

    def idle_installed(self, cpu) -> bool:
        handle = self._handle(cpu)
        return bool(self.dll.bf_idle_installed(handle)) if handle else False


def _ext() -> str:
    return ".dylib" if sys.platform == "darwin" else (".dll" if os.name == "nt" else ".so")


def _build_cmd(out_path: str):
    """Compiler command lines to try, most specific first."""
    src = _SOURCE
    if sys.platform == "darwin":
        flags = ["-O2", "-fPIC", "-dynamiclib"]
    elif os.name == "nt":
        flags = ["-O2", "-shared"]
    else:
        flags = ["-O2", "-fPIC", "-shared"]
    return [[cc] + flags + ["-o", out_path, src] for cc in ("cc", "clang", "gcc")]


def _cache_dir() -> str:
    with open(_SOURCE, "rb") as f:
        digest = hashlib.sha1(f.read()).hexdigest()[:16]
    tag = f"{sys.platform}-{platform.machine()}-{digest}"
    root = os.environ.get("VBRAIN_NATIVE_CACHE") or os.path.join(
        tempfile.gettempdir(), "dsmc2-vbrain-native")
    return os.path.join(root, tag)


def _prebuilt_path() -> Optional[str]:
    p = os.path.join(_PREBUILT, f"{sys.platform}-{platform.machine()}", "busfast" + _ext())
    return p if os.path.isfile(p) else None


def _compile_into_cache() -> Optional[str]:
    out_dir = _cache_dir()
    out = os.path.join(out_dir, "busfast" + _ext())
    if os.path.isfile(out):
        return out
    os.makedirs(out_dir, exist_ok=True)
    tmp = out + ".%d.tmp" % os.getpid()
    for cmd in _build_cmd(tmp):
        if shutil.which(cmd[0]) is None:
            continue
        try:
            subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=120)
        except Exception:
            continue
        if os.path.isfile(tmp):
            os.replace(tmp, out)
            return out
    try:
        os.unlink(tmp)
    except OSError:
        pass
    return None


def available() -> bool:
    return get() is not None


def get() -> Optional[_Shim]:
    """The shim, building it on first use; None when unavailable on this machine."""
    global _lib, _loaded
    if _loaded:
        return _lib
    _loaded = True
    if os.environ.get("VBRAIN_NO_NATIVE"):
        return None
    path = _prebuilt_path() or _compile_into_cache()
    if not path:
        return None
    try:
        _lib = _Shim(ctypes.CDLL(path))
    except OSError:
        _lib = None
    return _lib


def active() -> Optional[_Shim]:
    """The shim only if it is already loaded (never triggers a build)."""
    return _lib


def describe() -> str:
    return ("native accelerator: loaded" if get() is not None
            else "native accelerator: unavailable (pure-Python hooks)")
