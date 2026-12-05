"""
Regression tests for emulator/docs/DEPTH_ROADMAP.md Priorities 1, 2, and 3:
  1. YAFFS2 multi-object /image2 partition staging (cdb2/factory.db + presets + Xtensa blobs)
  2. Real-FW CDB2 GET/SET/RESET/Preset round-trip & SATA_HostInit/PortReset
  3. TraceProbe AddrMap translation & real-HW stolen-instruction trampoline export
  4. Xtensa LX ISA regression checks + differential objdump verification on real ISP/IOB binaries
  5. RE-grounded Sidekick STM32F303 (#$SIDEHD) + FlatUI 160x128 RGB OLED model
"""

import re
import struct
import sqlite3
import tempfile
import os
import pytest

from conftest import requires_firmware
from emulator.camera import Dsmc2Camera
from emulator.coprocessors.xtensa import (
    Iob0Coprocessor,
    Iob1Coprocessor,
    IspCoprocessor,
    XtensaCore,
)
from emulator.core.addrmap import AddrMap
from emulator.core.trace_probe import (
    TraceProbe,
    encode_arm_branch,
    build_trampoline_words,
)
from emulator.devices.gpmc import OmapGpmc
from emulator.devices.nand_image import (
    PAGE_SIZE,
    PAGES_PER_BLOCK,
    PARTITIONS,
    build_default_xtensa_blobs,
    build_minimal_factory_db_blob,
    build_yaffs_tree_chunks,
    write_image_partition,
)
from emulator.devices.sidekick import FlatUiDisplay, SidekickMcu


# ---------------------------------------------------------------------------
# Priority 1 — YAFFS2 multi-object /image2 stager & compact SQLite DB
# ---------------------------------------------------------------------------

def test_minimal_factory_db_valid_sqlite_schema():
    blob = build_minimal_factory_db_blob()
    assert blob.startswith(b"SQLite format 3\x00")
    fd, tmp = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        with open(tmp, "wb") as f:
            f.write(blob)
        db = sqlite3.connect(tmp)
        tables = {
            r[0]
            for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert {"parameters", "key_sources", "key_events", "key_actions"} <= tables
        val = db.execute(
            "SELECT default_value FROM parameters WHERE name='COMM_IP_ADDRESS'"
        ).fetchone()
        assert val == (168430090,)
        db.close()
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def test_yaffs_tree_chunks_advances_seq_per_block():
    big_blob = b"A" * (PAGES_PER_BLOCK * PAGE_SIZE + 512)
    chunks = build_yaffs_tree_chunks({"dir": {"big.bin": big_blob}}, seq_base=0x1000)
    # chunk 0 is dir hdr, chunk 1 is file hdr, data chunks span into block 1
    first_seq = struct.unpack("<I", chunks[0][2][4:8])[0]
    last_seq = struct.unpack("<I", chunks[-1][2][4:8])[0]
    assert first_seq == 0x1000
    assert last_seq == 0x1001


def test_write_image_partition_programs_image2_block():
    gpmc = OmapGpmc()
    info = write_image_partition(
        gpmc, image_start_block=PARTITIONS[2][1], include_xtensa_blobs=True
    )
    assert info["pages"] > 6
    page0 = gpmc.nand_image[PARTITIONS[2][1] * PAGES_PER_BLOCK]
    # Dir header obj_type == 3 ("cdb2" at OH+0x0A)
    assert struct.unpack("<I", page0[:4])[0] == 3
    assert page0[0x0A:0x0E] == b"cdb2"


# ---------------------------------------------------------------------------
# Priority 3, Tip #1 — TraceProbe & real-HW trampoline generation
# ---------------------------------------------------------------------------

def test_trampoline_encoding_roundtrip():
    target_pc = 0x8007FB58
    tramp_addr = 0x80F00000
    logger_addr = 0x808438C4
    stolen = 0xE92D4FF0  # push {r4-r11, lr}

    hook_b = encode_arm_branch(target_pc, tramp_addr, link=False)
    assert (hook_b >> 24) == 0xEA

    words = build_trampoline_words(
        target_pc=target_pc,
        probe_id=3,
        displaced_insn=stolen,
        trampoline_addr=tramp_addr,
        logger_fn_addr=logger_addr,
    )
    assert len(words) == 6
    assert words[0] == 0xE92D500F
    assert words[1] == 0xE3A00003
    assert (words[2] >> 24) == 0xEB
    assert words[3] == 0xE8BD500F
    assert words[4] == stolen
    assert (words[5] >> 24) == 0xEA


# ---------------------------------------------------------------------------
# Priority 3, Tip #2 — Xtensa upload + Sidekick MCU core
# ---------------------------------------------------------------------------

def test_xtensa_upload_segment_tracks_iram_and_dram(tmp_path):
    cam = Dsmc2Camera(str(tmp_path))
    blobs = build_default_xtensa_blobs()
    cam.isp1.upload_segment(cam.isp1.DRAM_BASE, blobs["isp"]["dram.bin"])
    cam.isp1.upload_segment(cam.isp1.IRAM_BASE, blobs["isp"]["iram.bin"])
    cam.isp1.release_reset()

    status = cam.isp1.get_status()
    assert status["launched_by_fw"] is True
    assert status["state"] in ("RUNNING", "IDLE")
    assert status["dram_uploaded_bytes"] == len(blobs["isp"]["dram.bin"])
    assert status["iram_uploaded_bytes"] == len(blobs["isp"]["iram.bin"])
    assert bytes(cam.isp1.iram[:12]) == b"ISP_IRAM_741"
    assert bytes(cam.isp1.dram[:12]) == b"ISP_DRAM_741"
    assert status["real_instructions_retired"] >= 5
    assert cam.isp1.mmio_writes.get(0x3FFE8000) == 1


def test_sidekick_mcu_controls_and_oled(tmp_path):
    cam = Dsmc2Camera(str(tmp_path))
    sk: SidekickMcu = cam.sidekick
    # RE-grounded STM32F303 (sidehd.1.bin) + downstream FlatUI (flatui.1.bin)
    assert sk.FLASH_SIZE == 256 * 1024
    assert sk.SRAM_SIZE == 40 * 1024
    assert sk.APP_FLASH_BASE == 0x08020000
    assert sk.INITIAL_SP == 0x200048E0
    assert sk.OLED_WIDTH == FlatUiDisplay.OLED_WIDTH == 160
    assert sk.OLED_HEIGHT == FlatUiDisplay.OLED_HEIGHT == 128
    assert len(sk.framebuffer) == 160 * 128 * 3
    assert len(sk.flatui.framebuffer_rgb565) == 160 * 128 * 2

    # Camera link handshake speaks ASCII #$SIDEHD:C|S:<cmd>: (not RCP2)
    assert sk.handle_camera_frame("#$SIDEHD:C:SMWHO:") == "#$SIDEHD:S:SMWHO:SIDEHD:"
    assert sk.handle_camera_frame("#$SIDEHD:C:SMVER:") == "#$SIDEHD:S:SMVER:V5C:"
    assert sk.handle_camera_frame("#$SIDEHD:C:FUIBRT:75:") == "#$FUI:S:FUIBRTAK:"
    assert sk.flatui.brightness == 75

    before_pixels = bytes(sk.framebuffer)
    res_rot = sk.press_button("ROTARY_CW")
    assert res_rot["sidehd_frame"].startswith("#$SIDEHD:S:KEYCODE:")
    assert res_rot["sidehd_frame"] == sk.usart1_tx[-1]
    # Scroll wheel quadrature advances GPIOA IDR + relays FUILCD update over USART2 to FlatUI
    assert (sk.gpioa_idr & 0x3) == 0b01
    assert len(sk.usart2_tx) >= 1 and sk.usart2_tx[-1].startswith("#$FUI:C:FUILCD:")
    assert len(cam.uarts[3].rx_queue) > 0
    assert cam.rcp.state["iso"] == "1000"
    assert sk.telemetry["iso"] == 1000
    assert bytes(sk.framebuffer) != before_pixels

    png = sk.render_oled_png_bytes()
    assert png.startswith(b"\x89PNG\r\n\x1a\n")

    res_menu = sk.press_button("MENU")
    assert res_menu["active_page"] == "ISO"
    assert sk.get_status()["oled_lit_pixels"] > 100
    assert sk.get_status()["oled_resolution"] == "160x128"

    cam.rcp.state["iso"] = "1600"
    sk.sync_from_camera(cam)
    assert sk.telemetry["iso"] == 1600


def test_xtensa_decoder_isa_regressions():
    """Verify every Xtensa LX instruction fixed from GNU xtensa-esp-elf-as/objdump review."""
    base = XtensaCore.RESET_VECTOR

    def _run_one(insn_bytes: bytes, setup=None, pc: int = base):
        c = Iob0Coprocessor()
        c.state = XtensaCore.STATE_RUNNING
        c.pc = pc
        off = pc - c.IRAM_BASE
        c.iram[off : off + len(insn_bytes)] = insn_bytes
        if setup:
            setup(c)
        mnem = c.decode_and_step()
        return c, mnem

    # RET (0x000080 -> 80 00 00) & RETW (0x000090 -> 90 00 00) & JX a3 (0x0003a0 -> a0 03 00)
    c, m = _run_one(bytes.fromhex("800000"), lambda x: x.regs.__setitem__(0, base + 0x20))
    assert m == "RET" and c.pc == base + 0x20

    def _setup_retw(x):
        x.windowbase = 2
        x.windowstart = 0b101
        x.ar[0] = 0
        x.regs[0] = (1 << 30) | ((base + 0x40) & 0x3FFFFFFF)

    c, m = _run_one(bytes.fromhex("900000"), _setup_retw)
    assert m == "RETW" and c.windowbase == 1 and c.pc == base + 0x40

    c, m = _run_one(bytes.fromhex("a00300"), lambda x: x.regs.__setitem__(3, base + 0x80))
    assert m == "JX" and c.pc == base + 0x80

    # WSR.SAR a2 (20 03 13) and RSR.PS a2 (20 e6 03)
    c, m = _run_one(bytes.fromhex("200313"), lambda x: x.regs.__setitem__(2, 17))
    assert m == "WSR.SAR" and c.sar == 17

    c, m = _run_one(bytes.fromhex("20e603"), lambda x: setattr(x, "ps", 0x00050020))
    assert m == "RSR.PS" and c.regs[2] == 0x00050020

    # SLLI / SRLI / SRAI / EXTUI with distinct register a5 and varying shift/mask nibbles
    c, m = _run_one(bytes.fromhex("c03511"), lambda x: x.regs.__setitem__(5, 0xABCD))
    assert m == "SLLI" and c.regs[3] == 0xABCD0

    c, m = _run_one(bytes.fromhex("c03501"), lambda x: x.regs.__setitem__(5, 0xABCD))
    assert m == "SLLI" and c.regs[3] == ((0xABCD << 20) & 0xFFFFFFFF)

    c, m = _run_one(bytes.fromhex("503741"), lambda x: x.regs.__setitem__(5, 0x12345))
    assert m == "SRLI" and c.regs[3] == (0x12345 >> 7)

    c, m = _run_one(bytes.fromhex("503721"), lambda x: x.regs.__setitem__(5, 0xFFFFF000))
    assert m == "SRAI" and c.regs[3] == ((0xFFFFF000 - 0x100000000) >> 7 & 0xFFFFFFFF)

    c, m = _run_one(bytes.fromhex("503431"), lambda x: x.regs.__setitem__(5, 0x80000000))
    assert m == "SRAI" and c.regs[3] == ((0x80000000 - 0x100000000) >> 20 & 0xFFFFFFFF)

    c, m = _run_one(bytes.fromhex("503834"), lambda x: x.regs.__setitem__(5, 0xABCD))
    assert m == "EXTUI" and c.regs[3] == 0xB

    c, m = _run_one(bytes.fromhex("503455"), lambda x: x.regs.__setitem__(5, 0xABC00000))
    assert m == "EXTUI" and c.regs[3] == ((0xABC00000 >> 20) & 0x3F)

    # BEQZ.N a2, +12 (8c c2) / BNEZ.N a2, +10 (cc a2) / MOVI.N a2, 5 (0c 52)
    c, m = _run_one(bytes.fromhex("8cc2"), lambda x: x.regs.__setitem__(2, 0))
    assert m == "BEQZ.N" and c.pc == base + 12 + 4

    c, m = _run_one(bytes.fromhex("cca2"), lambda x: x.regs.__setitem__(2, 7))
    assert m == "BNEZ.N" and c.pc == base + 10 + 4

    c, m = _run_one(bytes.fromhex("0c52"), lambda x: x.regs.__setitem__(2, 99))
    assert m == "MOVI.N" and c.regs[2] == 5

    # BLTZ a2 (96 62 02) / BGEZ a2 (d6 32 02) / BEQI a2, 4 (26 42 20) / BLTUI a2, 4 (b6 42 14)
    c, m = _run_one(bytes.fromhex("966202"), lambda x: x.regs.__setitem__(2, 0xFFFFFFFF))
    assert m == "BLTZ" and c.pc == base + 0x26 + 4

    c, m = _run_one(bytes.fromhex("d63202"), lambda x: x.regs.__setitem__(2, 0))
    assert m == "BGEZ" and c.pc == base + 0x23 + 4

    c, m = _run_one(bytes.fromhex("264220"), lambda x: x.regs.__setitem__(2, 4))
    assert m == "BEQI" and c.pc == base + 0x20 + 4

    c, m = _run_one(bytes.fromhex("b64214"), lambda x: x.regs.__setitem__(2, 2))
    assert m == "BLTUI" and c.pc == base + 0x14 + 4

    # L32R one-extension when imm16 < 0x8000 (LITBASE=0 -> uses one-extended negative offset)
    def _setup_l32r_litbase(x):
        x.litbase = 0x40001001  # LITBASE active: base = 0x40001000
        # off32 = ((0xFFFF0000 | 0xFFFF) << 2) = -4 -> literal at 0x40000FFC
        struct.pack_into("<I", x.iram, 0x0FFC, 0xCAFEBABE)

    c, m = _run_one(bytes.fromhex("21ffff"), _setup_l32r_litbase)
    assert m == "L32R" and c.regs[2] == 0xCAFEBABE

    # upload_segment must NOT reset pc back to IRAM_BASE on IRAM writes
    core = IspCoprocessor()
    core.pc = 0x40001234
    core.upload_segment(0x40001000, b"\x06\x00\x00\x00")
    assert core.pc == 0x40001234


def test_trace_probe_and_asic_hooks_translate_addr_map(tmp_path):
    """Verify TraceProbe and ASIC upload hooks translate stock PCs through AddrMap."""
    delta = 0x2000
    relink_map = AddrMap([(0x80000000, 0x82000000, 0x80000000 + delta, ".text")])
    cam = Dsmc2Camera(str(tmp_path))
    cam.set_addr_map(relink_map)

    assert cam.fw(cam.CDB2_INIT_ADDR) == cam.CDB2_INIT_ADDR + delta
    probe = cam.install_trace_probe()
    assert len(probe._hook_handles) == len(probe.points)

    # Seed displaced instructions at relinked PCs and confirm patch table targets relinked addrs
    for stock_pc in probe.points:
        cam.bus.write_u32(stock_pc + delta, 0xE92D4FF0)
    patches = probe.build_hw_patch_table(cam)
    by_label = {p.label: p for p in patches}
    assert by_label["cdb2_init"].target_pc == cam.CDB2_INIT_ADDR + delta

    # Firing UC_HOOK_CODE on relinked PCs triggers TraceProbe and translated ASIC upload hooks
    cam.cpu.sp = 0x881D0000
    cam.bus.write_u32(cam.CDB2_INIT_ADDR + delta + 4, 0xE1A00000)
    cam.cpu.run(cam.CDB2_INIT_ADDR + delta, cam.CDB2_INIT_ADDR + delta + 4, count=1)
    assert "cdb2_init" in probe.milestones_hit()
    assert probe.events[0].pc == cam.CDB2_INIT_ADDR + delta
    assert probe.events[0].stock_pc == cam.CDB2_INIT_ADDR

    # Trigger translated IOB_WORD_WRITE_ADDR hook at stock_pc + delta
    cam._active_iob_upload_core = 0
    cam.cpu.set_r(0, 0x40000400)
    cam.cpu.set_r(1, 0xDEADBEEF)
    cam.bus.write_u32(cam.IOB_WORD_WRITE_ADDR + delta, 0xE1A00000)
    cam.bus.write_u32(cam.IOB_WORD_WRITE_ADDR + delta + 4, 0xE1A00000)
    cam.cpu.run(cam.IOB_WORD_WRITE_ADDR + delta, cam.IOB_WORD_WRITE_ADDR + delta + 4, count=1)
    assert cam.iob0.iram_uploaded_bytes == 4
    assert struct.unpack_from("<I", cam.iob0.iram, 0x400)[0] == 0xDEADBEEF


def test_xtensa_real_fw_binaries_differential_objdump():
    """Differential test: step real ISP/IOB0/IOB1 binaries from RESET_VECTOR vs GNU objdump."""
    base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    slot_dir = os.path.join(base_dir, "firmware_store", "unpacked", "scarlet_w_7_4_1", "slot")
    fixture_path = os.path.join(os.path.dirname(__file__), "fixtures", "xtensa_reset_objdump.txt")
    if not os.path.exists(os.path.join(slot_dir, "isp", "iram.bin")):
        pytest.skip("requires unpacked Scarlet-W Xtensa binaries")

    ref: dict = {}
    sec = None
    with open(fixture_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line.startswith("[") and line.endswith("]"):
                sec = line[1:-1]
                ref[sec] = {}
                continue
            m = re.match(r"^([0-9a-fA-F]+):\s+[0-9a-fA-F]+\s+([a-zA-Z0-9_.]+)", line)
            if m and sec:
                ref[sec][int(m.group(1), 16)] = m.group(2).lower()

    cases = [
        ("isp", IspCoprocessor(), 5390, 0x40003F50),
        ("iob0", Iob0Coprocessor(), 3900, 0x40004388),
        ("iob1", Iob1Coprocessor(), 650, 0x40002388),
    ]
    for name, core, steps, expected_main in cases:
        iram = os.path.join(slot_dir, name, "iram.bin")
        dram = os.path.join(slot_dir, name, "dram.bin")
        assert core.load_binaries(iram, dram) is True
        core.release_reset(initial_steps=0)
        assert core.pc == core.RESET_VECTOR

        visited = set()
        for step_idx in range(steps):
            pc = core.pc
            visited.add(pc)
            mnem = core.decode_and_step().lower()
            assert pc in ref[name], f"{name} step {step_idx}: PC 0x{pc:08X} ({mnem}) missing from objdump"
            assert mnem == ref[name][pc], (
                f"{name} step {step_idx} @ 0x{pc:08X}: emu={mnem} != objdump={ref[name][pc]}"
            )

        assert core.real_instructions_retired == steps
        # Reset handler ran WSR.PS/WINDOWBASE/WINDOWSTART/EXCSAVE, cleared .bss, and CALL4 entered main()
        assert expected_main in visited
        assert (core.ps & 0x00040020) == 0x00040020
        assert core.windowbase >= 1


def test_sidekick_web_studio_api(tmp_path):
    import json
    import threading
    import urllib.request
    from emulator.ui.web import WebStudio, ThreadedHTTPServer, create_handler, find_free_port

    port = find_free_port(8950)
    studio = WebStudio(str(tmp_path), host="127.0.0.1", port=port)
    handler = create_handler(studio)
    server = ThreadedHTTPServer(("127.0.0.1", port), handler)
    srv = threading.Thread(target=server.serve_forever, daemon=True)
    srv.start()
    try:
        base = f"http://127.0.0.1:{port}"
        st = json.loads(urllib.request.urlopen(base + "/api/sidekick/status").read().decode())
        assert st["oled_resolution"] == "160x128"
        assert st["app_flash_base"] == "0x08020000"
        assert st["initial_sp"] == "0x200048E0"

        req = urllib.request.Request(
            base + "/api/sidekick/button",
            data=json.dumps({"button": "ROTARY_CW"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        btn_res = json.loads(urllib.request.urlopen(req).read().decode())
        assert btn_res["status"] == "ok"
        assert btn_res["event"]["sidehd_frame"].startswith("#$SIDEHD:S:KEYCODE:")
        assert btn_res["sidekick"]["telemetry"]["iso"] == 1000

        png = urllib.request.urlopen(base + "/api/sidekick/oled.png").read()
        assert png.startswith(b"\x89PNG\r\n\x1a\n")
    finally:
        server.shutdown()


# ---------------------------------------------------------------------------
# Live firmware-backed tests (Priorities 1, 2, 3 end-to-end on Scarlet-W 7.4.1)
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def booted_late_init(tmp_path_factory):
    root = tmp_path_factory.mktemp("depth_fw")
    cam = Dsmc2Camera(str(root))
    fw_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        "firmware_store",
        "unpacked",
        "scarlet_w_7_4_1",
        "slot",
        "dsmc_program.mem",
    )
    cam.load_firmware(fw_path)
    probe = cam.install_trace_probe()
    cam.boot_to_late_init()
    return cam, probe


@requires_firmware
def test_live_fw_trace_probe_and_hw_patches(booted_late_init):
    cam, probe = booted_late_init
    hits = probe.milestones_hit()
    assert "mount_all_partitions" in hits
    assert "cdb2_init" in hits
    patches = probe.build_hw_patch_table(cam)
    assert len(patches) == len(probe.points)
    cdb2_patch = next(p for p in patches if p.label == "cdb2_init")
    assert cdb2_patch.displaced_insn != 0
    assert len(cdb2_patch.trampoline_words) == 6


@requires_firmware
def test_live_fw_cdb2_get_and_set_roundtrip(booted_late_init):
    cam, _ = booted_late_init
    assert cam.bus.read_u32(cam.fw(cam.CDB2_READY_FLAG_ADDR)) != 0
    assert cam.bus.read_u32(cam.fw(cam.CDB2_ATTACH_STMT_ADDR)) != 0
    assert cam.bus.read_u32(cam.fw(cam.CDB2_GET_STMT_ADDR)) != 0
    assert cam.bus.read_u32(cam.fw(cam.CDB2_SET_STMT_ADDR)) != 0

    rc_ip, ip_val = cam.fw_cdb2_get_uint32("COMM_IP_ADDRESS")
    assert rc_ip == 0
    assert ip_val == 168430090

    rc_set = cam.fw_cdb2_set_uint32("DEBUG_ENABLE_SHELL", 1)
    assert rc_set == 0
    rc_get, new_val = cam.fw_cdb2_get_uint32("DEBUG_ENABLE_SHELL")
    assert rc_get == 0
    assert new_val == 1

    # Single-parameter reset drops the user.db override back to factory default (0)
    assert cam.fw_cdb2_reset_param("DEBUG_ENABLE_SHELL") == 0
    rc_rst, rst_val = cam.fw_cdb2_get_uint32("DEBUG_ENABLE_SHELL")
    assert rc_rst == 0
    assert rst_val == 0

    # Full factory-defaults reset unlinks /data/cdb2/user.db and re-compiles CDB2 cleanly
    assert cam.fw_cdb2_set_uint32("COMM_IP_ADDRESS", 0x0A000001) == 0
    assert cam.fw_cdb2_reset_to_factory_defaults() == 0
    rc_ip2, ip_val2 = cam.fw_cdb2_get_uint32("COMM_IP_ADDRESS")
    assert rc_ip2 == 0
    assert ip_val2 == 168430090


@requires_firmware
def test_live_fw_sata_media_present_probe(booted_late_init):
    cam, _ = booted_late_init
    assert cam.fw_sata_media_present(True) == 1
    assert cam.fw_sata_media_present(False) == 0
    assert cam.fw_sata_media_present(True) == 1


@requires_firmware
def test_live_fw_cdb2_preset_inspect_and_apply(booted_late_init):
    cam, _ = booted_late_init
    assert cam.fw_cdb2_preset_has_param("cinema", "ISO_SPEED") is True
    assert cam.fw_cdb2_preset_has_param("cinema", "NONEXISTENT_PARAM") is False

    # Reset DEBUG_ENABLE_SHELL to 0, then apply /image2/cdb2/presets/cinema.preset (sets it to 1)
    assert cam.fw_cdb2_reset_param("DEBUG_ENABLE_SHELL") == 0
    rc_pre, val_pre = cam.fw_cdb2_get_uint32("DEBUG_ENABLE_SHELL")
    assert rc_pre == 0 and val_pre == 0

    rc_apply = cam.fw_cdb2_apply_preset("cinema")
    assert rc_apply == 0
    rc_post, val_post = cam.fw_cdb2_get_uint32("DEBUG_ENABLE_SHELL")
    assert rc_post == 0 and val_post == 1
    assert cam.fw_cdb2_reset_param("DEBUG_ENABLE_SHELL") == 0


@requires_firmware
def test_live_fw_sata_host_init_and_port_reset(booted_late_init):
    cam, _ = booted_late_init
    res = cam.fw_sata_host_and_port_init()
    assert res["dev_ptr"] != 0
    assert res["hba_ptr"] != 0
    assert res["host_init_rc"] == 0
    assert res["port_reset_rc"] == 0


def test_xtensa_c2c_doorbell_bridges_to_iob_xaui_window(tmp_path):
    cam = Dsmc2Camera(str(tmp_path))
    assert cam.iob_xaui.xtensa_ack_count == 0
    cam.iob0.handle_c2c_command(0x26, [0x01])
    assert cam.iob_xaui.xtensa_ack_count == 1
    assert cam.iob_xaui.value_for(0x0B0018) == 0x00020000
    assert cam.iob0.mmio_writes[0x3FFE8000] == 0x00020026


@requires_firmware
def test_live_fw_asic_xtensa_upload(booted_late_init):
    cam, _ = booted_late_init
    # Trigger real firmware's isp_load_from_embedded & iob_load_from_embedded directly
    rc_isp = cam.call_function(cam.ISP_LOAD_EMBEDDED_ADDR, [], max_instructions=2_000_000)
    rc_iob0 = cam.call_function(cam.IOB_LOAD_EMBEDDED_ADDR, [0], max_instructions=2_000_000)
    rc_iob1 = cam.call_function(cam.IOB_LOAD_EMBEDDED_ADDR, [1], max_instructions=2_000_000)
    assert rc_isp == 1
    assert rc_iob0 == 1
    assert rc_iob1 == 1
    assert cam.isp1.iram_uploaded_bytes >= 64
    assert cam.isp1.dram_uploaded_bytes >= 64
    assert cam.isp1.launched_by_fw is True
    assert cam.isp1.real_instructions_retired >= 5
    assert cam.isp1.mmio_writes.get(0x3FFE8000) == 1
    assert cam.iob0.iram_uploaded_bytes >= 64
    assert cam.iob0.dram_uploaded_bytes >= 64
    assert cam.iob0.launched_by_fw is True
    assert cam.iob0.real_instructions_retired >= 5
    assert cam.iob1.iram_uploaded_bytes >= 64
    assert cam.iob1.dram_uploaded_bytes >= 64
    assert cam.iob1.launched_by_fw is True
    assert cam.iob1.real_instructions_retired >= 5
