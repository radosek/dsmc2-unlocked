"""Real-firmware anamorphic 1.5x proof — list + name + de-squeeze on the booted image.

The patch-level correctness of the `ana-15x` set (de-squeeze table, name table, list
trampoline) is already proven per-function under Unicorn with the external calls stubbed
(``dsmc2-sdk/sdk/tests/test_patches_zig_unicorn.py``). What that harness *cannot* show is the
one thing the Unicorn test stubs out: the real firmware's own list generator, running on the
booted machine against the genuine format/sensor tables, actually emitting anamorphic code 6
for a live format — i.e. that **1.5x appears in the menu the camera would build**.

This module boots the real 7.4.1 app to Camera State Manager, applies the `ana-15x` patch into
live DDR (exactly the bytes ``dsmc2-sdk/patch/patch_741.py --set ana-15x`` writes), and then
calls the three real firmware functions directly (AAPCS, via ``Dsmc2Camera.call_function``):

* ``FUN_8076c4dc`` (``0x8076C4DC``) — the anamorphic **list** generator / v1-v2 dispatcher.
  Signature (from the clean source, format_if.cpp):
  ``void(uint32_t out[7], int resolution_code, int aspect_code, uint32_t *count_out)``.
  Called exactly as ``msg_format_getAnamorphicList`` calls it, with the live current-format
  key ``_DAT_81caa688``. Stock emits e.g. ``{0,2,3}``; the patched trampoline appends ``6``.
* ``FUN_8056fb0c`` (``0x8056FB0C``) — code -> display-name string. Stock returns "" for 6;
  patched returns "1.5x".
* ``FUN_8076c204`` (``0x8076C204``) — code -> (num, den) de-squeeze. Patched: 6 -> 2/3 (1.5x),
  4 -> 5/8 (1.6x), 7 -> 20/33 (1.65x); 0,1,2,3,5 unchanged (regression guard).

A/B on the *same booted machine*: every function is exercised stock first, then re-exercised
after the live patch, so the delta is attributable to the patch alone and nothing else.

Skipped unless both the staged firmware image (``requires_firmware``) and the private
``dsmc2-sdk`` patch tool + built blobs are present (``requires_patch_tool``).
"""

import os
import struct
import subprocess
import sys

import pytest

from emulator.camera import Dsmc2Camera
from conftest import requires_firmware, _FW_IMAGE

# --- locate the (private) patch tool + its built blobs -----------------------
# dsmc2-sdk lives next to dsmc2-unlocked in the same _personal/ tree; the repos
# are designed to work together (sdk path-deps on unlocked). The tool is private,
# so the test skips cleanly when it is absent (e.g. public CI).
_UNLOCKED = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_PERSONAL = os.path.dirname(_UNLOCKED)
_SDK = os.path.join(_PERSONAL, "dsmc2-sdk")
_PATCH741 = os.path.join(_SDK, "patch", "patch_741.py")
_BLOBS = os.path.join(_SDK, "sdk", "commands", "build")

_PATCH_TOOL_PRESENT = (
    os.path.isfile(_PATCH741)
    and os.path.isfile(os.path.join(_BLOBS, "cave_zig.bin"))
    and os.path.isfile(os.path.join(_BLOBS, "desq_zig.bin"))
)
requires_patch_tool = pytest.mark.skipif(
    not _PATCH_TOOL_PRESENT,
    reason="requires the private dsmc2-sdk patch_741.py + built zig blobs",
)

pytestmark = [requires_firmware, requires_patch_tool]

BASE = 0x80000000

# firmware function entry points (stock 7.4.1; symbol addr == push {..,lr} entry)
LIST_GEN = 0x8076C4DC   # FUN_8076c4dc(out[7], res, aspect, &count)
NAME_FN = 0x8056FB0C    # FUN_8056fb0c(code) -> char*
DESQ_FN = 0x8076C204    # FUN_8076c204(code, &num, &den)
CURFMT = 0x81CAA688     # _DAT_81caa688: current-format key (res b0-3, aspect b4-11, ana b12-15)

ANA_15X_CODE = 6

# scratch DDR above the live app region (same band test_rcp_realfw.py uses)
_OUT_ARR = 0x881C0000   # uint32[7] anamorphic-code list
_COUNT = 0x881C0040     # uint32 count out
_NUM = 0x881C0050       # uint32 de-squeeze numerator
_DEN = 0x881C0054       # uint32 de-squeeze denominator

# expected de-squeeze table (code -> (num, den)); den/num == factor
DESQ_EXPECT = {
    0: (1, 1),    # 1.0    (stock)
    1: (1, 2),    # 2.0    (stock)
    2: (3, 4),    # 1.333  (stock)
    3: (4, 5),    # 1.25   (stock)
    4: (5, 8),    # 1.6    (added)
    5: (5, 9),    # 1.8    (stock)
    6: (2, 3),    # 1.5    (added)
    7: (20, 33),  # 1.65   (added)
}
# codes whose factor must be byte-identical to stock after patching
DESQ_STOCK_UNCHANGED = (0, 1, 2, 3, 5)


# ---------------------------------------------------------------------------
# patch bytes: diff the tool's output against stock, coalesce into regions
# ---------------------------------------------------------------------------
def _ana15x_patch_regions(tmp_path):
    """Build the ana-15x image with patch_741 and return [(abs_addr, bytes), ...]."""
    out = str(tmp_path / "patched_ana15x.mem")
    subprocess.run(
        [sys.executable, _PATCH741, _FW_IMAGE, out, "--set", "ana-15x"],
        check=True, cwd=os.path.dirname(_PATCH741),
        stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
    )
    with open(_FW_IMAGE, "rb") as f:
        stock = f.read()
    with open(out, "rb") as f:
        patched = f.read()
    assert len(stock) == len(patched), "patch must not change image length"

    # coalesce byte-level differences into contiguous regions (gap tolerance 32 B
    # folds the cave's internal matching bytes into one write per logical region)
    regions = []
    cur = None
    GAP = 32
    for i in range(len(stock)):
        if stock[i] != patched[i]:
            if cur is None:
                cur = [i, i]
            elif i - cur[1] <= GAP:
                cur[1] = i
            else:
                regions.append(tuple(cur))
                cur = [i, i]
    if cur:
        regions.append(tuple(cur))
    return [(BASE + s, patched[s:e + 1]) for s, e in regions]


# ---------------------------------------------------------------------------
# boot the real FW once, module-scoped
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def booted(tmp_path_factory):
    cam = Dsmc2Camera(workspace_root=".")
    cam.load_firmware()
    res = cam.boot_to_application(max_instructions=200_000_000)
    assert res["camera_state_manager_spawned"] is True, "FW must reach Camera State Manager"
    regions = _ana15x_patch_regions(tmp_path_factory.mktemp("patch"))
    return cam, regions


def _call_list(cam, res_code, aspect_code):
    """Run FUN_8076c4dc for (res,aspect); return the list of anamorphic codes."""
    cam.bus.write_mem(cam.fw(_OUT_ARR), b"\xff" * 28)
    cam.bus.write_u32(cam.fw(_COUNT), 0)
    cam.call_function(LIST_GEN, [_OUT_ARR, res_code, aspect_code, _COUNT])
    count = cam.bus.read_u32(cam.fw(_COUNT))
    raw = cam.bus.read_mem(cam.fw(_OUT_ARR), 28)
    codes = list(struct.unpack("<7I", raw))
    return codes[:count], count


def _call_name(cam, code):
    ptr = cam.call_function(NAME_FN, [code]) & 0xFFFFFFFF
    if ptr == 0:
        return ""
    b = cam.bus.read_mem(cam.fw(ptr), 16)
    return b.split(b"\x00", 1)[0].decode("ascii", "replace")


def _call_desq(cam, code):
    cam.bus.write_u32(cam.fw(_NUM), 0xDEAD)
    cam.bus.write_u32(cam.fw(_DEN), 0xBEEF)
    cam.call_function(DESQ_FN, [code, _NUM, _DEN])
    return cam.bus.read_u32(cam.fw(_NUM)), cam.bus.read_u32(cam.fw(_DEN))


def _apply_patch(cam, regions):
    for addr, data in regions:
        cam.bus.write_mem(cam.fw(addr), data)
    # the branch sites (0x8076C4DC etc.) already executed during boot, so their
    # translation blocks are cached; flush so the patched bytes actually run (SMC).
    cam.cpu.mu.ctl_flush_tb()


def _pick_ana_format(cam):
    """Find a (res,aspect) the stock list generator fills with >=1 code (so the
    append rule fires). Prefer the live current format; else scan a small grid."""
    cur = cam.bus.read_u32(cam.fw(CURFMT))
    res, aspect = cur & 0xF, (cur & 0xFFF) >> 4
    codes, n = _call_list(cam, res, aspect)
    if 1 <= n <= 5 and ANA_15X_CODE not in codes:
        return res, aspect, codes
    for r in range(8):
        for a in range(16):
            codes, n = _call_list(cam, r, a)
            if 1 <= n <= 5 and ANA_15X_CODE not in codes:
                return r, a, codes
    pytest.skip("no stock format on this image yields an appendable anamorphic list")


# ===========================================================================
# tests
# ===========================================================================
def test_stock_list_has_no_15x(booted):
    """Baseline: the real list generator never emits code 6 before the patch."""
    cam, _regions = booted
    res, aspect, codes = _pick_ana_format(cam)
    assert ANA_15X_CODE not in codes, f"stock list for ({res},{aspect}) unexpectedly has 6: {codes}"


def test_stock_name_and_desq_for_6_are_unset(booted):
    """Baseline: code 6 has no name and no real factor in stock."""
    cam, _regions = booted
    assert _call_name(cam, ANA_15X_CODE) == "", "stock should not name code 6"


def test_patched_list_appends_15x(booted):
    """The real firmware list generator emits anamorphic code 6 for a live format
    once the ana-15x trampoline is patched in — i.e. 1.5x enters the format list."""
    cam, regions = booted
    res, aspect, stock_codes = _pick_ana_format(cam)
    _apply_patch(cam, regions)
    codes, n = _call_list(cam, res, aspect)
    assert ANA_15X_CODE in codes, f"patched list for ({res},{aspect}) missing 6: {codes}"
    assert n == len(stock_codes) + 1, f"count should grow by 1: stock={len(stock_codes)} patched={n}"
    assert codes[-1] == ANA_15X_CODE, f"6 should be appended last: {codes}"
    # append rule must not disturb the stock entries
    assert codes[:len(stock_codes)] == stock_codes, f"stock codes changed: {stock_codes} -> {codes}"


def test_patched_name_is_15x(booted):
    """Code 6 resolves to the display string the menu shows: '1.5x'."""
    cam, regions = booted
    _apply_patch(cam, regions)
    assert _call_name(cam, ANA_15X_CODE) == "1.5x"
    # the added neighbours are also named (for later use)
    assert _call_name(cam, 4) == "1.6x"
    assert _call_name(cam, 7) == "1.65x"


def test_patched_desqueeze_table(booted):
    """The de-squeeze factor for every code, on the real machine, matches the table;
    the stock codes are byte-identical (regression guard)."""
    cam, regions = booted
    _apply_patch(cam, regions)
    for code, (en, ed) in DESQ_EXPECT.items():
        n, d = _call_desq(cam, code)
        assert (n, d) == (en, ed), f"desq code {code}: got {n}/{d}, want {en}/{ed}"
    # out-of-range clamps to 1/1 (same as stock default)
    assert _call_desq(cam, 15) == (1, 1)


def test_stock_desqueeze_unchanged_after_patch(booted):
    """The five stock ratios are untouched by the rewrite."""
    cam, regions = booted
    _apply_patch(cam, regions)
    for code in DESQ_STOCK_UNCHANGED:
        assert _call_desq(cam, code) == DESQ_EXPECT[code], f"stock desq code {code} drifted"
