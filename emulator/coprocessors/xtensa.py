"""
Tensilica Xtensa 32-bit Coprocessor Architecture & Coprocessor Subsystems.
Models IOB0 (SATA, HDMI, Accelerometer), IOB1 (Sensor Calibration & Defect Tables),
and ISP1/ISP2 (Wavelet REDCODE compression and DDR training).
"""

import os
import math
import zlib
import struct
from typing import Dict, Any, Callable, List, Optional, Tuple


class XtensaCore:
    """
    32-bit Tensilica Xtensa LX Coprocessor Core.
    IRAM: 0x40000000, DRAM: 0x3FFE0000.
    """

    IRAM_BASE = 0x40000000
    DRAM_BASE = 0x3FFE0000
    IRAM_SIZE = 64 * 1024
    DRAM_SIZE = 64 * 1024
    VECBASE = IRAM_BASE
    RESET_VECTOR = 0x40000400

    STATE_UNINITIALIZED = "UNINITIALIZED"
    STATE_READY = "READY"
    STATE_RUNNING = "RUNNING"
    STATE_IDLE = "IDLE"
    STATE_HALTED = "HALTED"

    _B4CONST = (-1, 1, 2, 3, 4, 5, 6, 7, 8, 10, 12, 16, 32, 64, 128, 256)
    _B4CONSTU = (32768, 65536, 2, 3, 4, 5, 6, 7, 8, 10, 12, 16, 32, 64, 128, 256)
    _SR_NAMES = {
        0: "LBEG",
        1: "LEND",
        2: "LCOUNT",
        3: "SAR",
        4: "BR",
        5: "LITBASE",
        72: "WINDOWBASE",
        73: "WINDOWSTART",
        160: "DBREAKC0",
        161: "DBREAKC1",
        209: "EXCSAVE1",
        210: "EXCSAVE2",
        211: "EXCSAVE3",
        212: "EXCSAVE4",
        213: "EXCSAVE5",
        214: "EXCSAVE6",
        215: "EXCSAVE7",
        228: "INTENABLE",
        230: "PS",
        231: "VECBASE",
        234: "CCOUNT",
        240: "CCOMPARE0",
        241: "CCOMPARE1",
        242: "CCOMPARE2",
    }

    def __init__(self, name: str, core_id: int):
        self.name = name
        self.core_id = core_id
        self.state = self.STATE_UNINITIALIZED

        # Windowed register file (64 physical ARs, active 16-entry window synced to regs)
        self.ar = [0] * 64
        self.regs = [0] * 16
        self.regs[1] = self.DRAM_BASE + self.DRAM_SIZE - 0x100  # default DRAM stack top 0x3FFEFF00
        self.pc = self.IRAM_BASE
        self.ps = 0x00040020  # WOE=1, User/Supervisor mode, IRQ enabled
        self.sar = 0
        self.litbase = 0
        self.vecbase = self.VECBASE
        self.windowbase = 0
        self.windowstart = 1
        self.lbeg = 0
        self.lend = 0
        self.lcount = 0
        self.special_regs: Dict[int, int] = {230: self.ps, 231: self.vecbase, 73: 1}

        # Memory Buffers
        self.iram = bytearray(self.IRAM_SIZE)
        self.dram = bytearray(self.DRAM_SIZE)

        self.cycles_executed = 0
        self.instructions_executed = 0
        self.real_instructions_retired = 0
        self.last_decoded_mnemonic = "NONE"
        self.mmio_writes: Dict[int, int] = {}

        # Real-FW ASIC upload telemetry (Priority 3, Tip #2)
        self.fw_upload_count = 0
        self.iram_uploaded_bytes = 0
        self.dram_uploaded_bytes = 0
        self.launched_by_fw = False
        self.upload_log: List[Tuple[int, int]] = []
        self.on_mmio_write: Optional[Callable[[int, int, int], None]] = None

    @staticmethod
    def _sign_extend(val: int, bits: int) -> int:
        sign_bit = 1 << (bits - 1)
        return (val & (sign_bit - 1)) - (val & sign_bit)

    def _sync_to_ar(self) -> None:
        base = (self.windowbase * 4) & 63
        for i in range(16):
            self.ar[(base + i) & 63] = self.regs[i] & 0xFFFFFFFF

    def _sync_from_ar(self) -> None:
        base = (self.windowbase * 4) & 63
        for i in range(16):
            self.regs[i] = self.ar[(base + i) & 63] & 0xFFFFFFFF

    def _read_sr(self, sr: int) -> int:
        if sr == 0:
            return self.lbeg & 0xFFFFFFFF
        if sr == 1:
            return self.lend & 0xFFFFFFFF
        if sr == 2:
            return self.lcount & 0xFFFFFFFF
        if sr == 3:
            return self.sar & 0x3F
        if sr == 5:
            return self.litbase & 0xFFFFFFFF
        if sr == 72:
            return self.windowbase & 0xF
        if sr == 73:
            return self.windowstart & 0xFFFF
        if sr == 230:
            return self.ps & 0xFFFFFFFF
        if sr == 231:
            return self.vecbase & 0xFFFFFFFF
        return self.special_regs.get(sr, 0)

    def _write_sr(self, sr: int, val: int) -> None:
        val &= 0xFFFFFFFF
        self.special_regs[sr] = val
        if sr == 0:
            self.lbeg = val
        elif sr == 1:
            self.lend = val
        elif sr == 2:
            self.lcount = val
        elif sr == 3:
            self.sar = val & 0x3F
        elif sr == 5:
            self.litbase = val
        elif sr == 72:
            self._sync_to_ar()
            self.windowbase = val & 0xF
            self._sync_from_ar()
        elif sr == 73:
            self.windowstart = val & 0xFFFF
        elif sr == 230:
            self.ps = val
        elif sr == 231:
            self.vecbase = val

    def read_u8(self, addr: int) -> int:
        addr &= 0xFFFFFFFF
        if self.IRAM_BASE <= addr < self.IRAM_BASE + self.IRAM_SIZE:
            return self.iram[addr - self.IRAM_BASE]
        if self.DRAM_BASE <= addr < self.DRAM_BASE + self.DRAM_SIZE:
            return self.dram[addr - self.DRAM_BASE]
        word = self.mmio_writes.get(addr & ~3, 0)
        return (word >> ((addr & 3) * 8)) & 0xFF

    def read_u16(self, addr: int) -> int:
        addr &= 0xFFFFFFFF
        if self.IRAM_BASE <= addr <= self.IRAM_BASE + self.IRAM_SIZE - 2:
            return struct.unpack_from("<H", self.iram, addr - self.IRAM_BASE)[0]
        if self.DRAM_BASE <= addr <= self.DRAM_BASE + self.DRAM_SIZE - 2:
            return struct.unpack_from("<H", self.dram, addr - self.DRAM_BASE)[0]
        word = self.mmio_writes.get(addr & ~3, 0)
        return (word >> ((addr & 2) * 8)) & 0xFFFF

    def read_u32(self, addr: int) -> int:
        """Read a 32-bit little-endian word from Xtensa private IRAM, DRAM, or MMIO."""
        addr &= 0xFFFFFFFF
        if self.IRAM_BASE <= addr <= self.IRAM_BASE + self.IRAM_SIZE - 4:
            off = addr - self.IRAM_BASE
            return struct.unpack_from("<I", self.iram, off)[0]
        if self.DRAM_BASE <= addr <= self.DRAM_BASE + self.DRAM_SIZE - 4:
            off = addr - self.DRAM_BASE
            return struct.unpack_from("<I", self.dram, off)[0]
        return self.mmio_writes.get(addr, 0)

    def write_u8(self, addr: int, val: int) -> None:
        addr &= 0xFFFFFFFF
        val &= 0xFF
        if self.DRAM_BASE <= addr < self.DRAM_BASE + self.DRAM_SIZE:
            self.dram[addr - self.DRAM_BASE] = val
        elif self.IRAM_BASE <= addr < self.IRAM_BASE + self.IRAM_SIZE:
            self.iram[addr - self.IRAM_BASE] = val
        if not (self.DRAM_BASE <= addr < self.DRAM_BASE + self.DRAM_SIZE) or (0x3FFE8000 <= addr < 0x3FFE9000):
            self.mmio_writes[addr] = val

    def write_u16(self, addr: int, val: int) -> None:
        addr &= 0xFFFFFFFF
        val &= 0xFFFF
        if self.DRAM_BASE <= addr <= self.DRAM_BASE + self.DRAM_SIZE - 2:
            struct.pack_into("<H", self.dram, addr - self.DRAM_BASE, val)
        elif self.IRAM_BASE <= addr <= self.IRAM_BASE + self.IRAM_SIZE - 2:
            struct.pack_into("<H", self.iram, addr - self.IRAM_BASE, val)
        if not (self.DRAM_BASE <= addr < self.DRAM_BASE + self.DRAM_SIZE) or (0x3FFE8000 <= addr < 0x3FFE9000):
            self.mmio_writes[addr] = val

    def write_u32(self, addr: int, val: int) -> None:
        """Write a 32-bit little-endian word into Xtensa private DRAM/IRAM or local MMIO."""
        addr &= 0xFFFFFFFF
        val &= 0xFFFFFFFF
        if self.DRAM_BASE <= addr <= self.DRAM_BASE + self.DRAM_SIZE - 4:
            off = addr - self.DRAM_BASE
            struct.pack_into("<I", self.dram, off, val)
        elif self.IRAM_BASE <= addr <= self.IRAM_BASE + self.IRAM_SIZE - 4:
            off = addr - self.IRAM_BASE
            struct.pack_into("<I", self.iram, off, val)
        if not (self.DRAM_BASE <= addr < self.DRAM_BASE + self.DRAM_SIZE) or (0x3FFE8000 <= addr < 0x3FFE9000):
            self.mmio_writes[addr] = val
            if self.on_mmio_write is not None and 0x3FFE8000 <= addr < 0x3FFE9000:
                self.on_mmio_write(self.core_id, addr, val)

    def decode_and_step(self) -> str:
        """Decode and execute one real Tensilica Xtensa LX instruction at ``self.pc``."""
        if not (self.IRAM_BASE <= self.pc < self.IRAM_BASE + self.IRAM_SIZE - 1):
            self.pc = self.RESET_VECTOR
            self.last_decoded_mnemonic = "RESET_PC"
            return "RESET_PC"

        off = self.pc - self.IRAM_BASE
        b0 = self.iram[off]
        b1 = self.iram[off + 1]
        is_narrow = (b0 & 0x08) != 0
        mnemonic = "NOP"

        if is_narrow:
            op0 = b0 & 0x0F
            t = (b0 >> 4) & 0x0F
            s = b1 & 0x0F
            r = (b1 >> 4) & 0x0F
            next_pc = self.pc + 2

            if op0 == 0x08:  # L32I.N at, as, imm4*4
                addr = (self.regs[s] + (r << 2)) & 0xFFFFFFFF
                self.regs[t] = self.read_u32(addr)
                mnemonic = "L32I.N"
            elif op0 == 0x09:  # S32I.N at, as, imm4*4
                addr = (self.regs[s] + (r << 2)) & 0xFFFFFFFF
                self.write_u32(addr, self.regs[t])
                mnemonic = "S32I.N"
            elif op0 == 0x0A:  # ADD.N ar, as, at
                self.regs[r] = (self.regs[s] + self.regs[t]) & 0xFFFFFFFF
                mnemonic = "ADD.N"
            elif op0 == 0x0B:  # ADDI.N ar, as, imm4 (t==0 -> -1)
                imm = -1 if t == 0 else t
                self.regs[r] = (self.regs[s] + imm) & 0xFFFFFFFF
                mnemonic = "ADDI.N"
            elif op0 == 0x0C:  # ST2: MOVI.N / BEQZ.N / BNEZ.N
                if (t & 0x8) == 0:  # MOVI.N as, imm7
                    raw7 = ((t & 0x07) << 4) | r
                    if (raw7 & 0x60) == 0x60:
                        raw7 -= 128
                    self.regs[s] = raw7 & 0xFFFFFFFF
                    mnemonic = "MOVI.N"
                elif (t & 0xC) == 0x8:  # BEQZ.N as, imm6
                    imm6 = ((t & 0x03) << 4) | r
                    if self.regs[s] == 0:
                        target = (self.pc + imm6 + 4) & 0xFFFFFFFF
                        if self.IRAM_BASE <= target < self.IRAM_BASE + self.IRAM_SIZE:
                            next_pc = target
                    mnemonic = "BEQZ.N"
                else:  # BNEZ.N as, imm6 ((t & 0xC) == 0xC)
                    imm6 = ((t & 0x03) << 4) | r
                    if self.regs[s] != 0:
                        target = (self.pc + imm6 + 4) & 0xFFFFFFFF
                        if self.IRAM_BASE <= target < self.IRAM_BASE + self.IRAM_SIZE:
                            next_pc = target
                    mnemonic = "BNEZ.N"
            elif op0 == 0x0D:  # ST3: MOV.N / RET.N / RETW.N / BREAK.N / NOP.N / ILL.N
                if r == 0:  # MOV.N at, as
                    self.regs[t] = self.regs[s] & 0xFFFFFFFF
                    mnemonic = "MOV.N"
                elif r == 0xF and s == 0 and t == 0:
                    mnemonic = "RET.N"
                    target = self.regs[0]
                    if self.IRAM_BASE <= target < self.IRAM_BASE + self.IRAM_SIZE:
                        next_pc = target
                    else:
                        next_pc = self.pc
                        self.state = self.STATE_IDLE
                elif r == 0xF and s == 0 and t == 1:
                    mnemonic = "RETW.N"
                    raw_a0 = self.regs[0]
                    inc = (raw_a0 >> 30) & 0x3
                    target = (self.pc & 0xC0000000) | (raw_a0 & 0x3FFFFFFF)
                    self._sync_to_ar()
                    if inc > 0:
                        self.windowstart &= ~(1 << self.windowbase)
                        self.windowbase = (self.windowbase - inc) & 0xF
                        self._sync_from_ar()
                    if raw_a0 != 0 and self.IRAM_BASE <= target < self.IRAM_BASE + self.IRAM_SIZE:
                        next_pc = target
                    else:
                        next_pc = self.pc
                        self.state = self.STATE_IDLE
                elif r == 0xF and t == 2:
                    mnemonic = "BREAK.N"
                    next_pc = self.pc
                    self.state = self.STATE_HALTED
                elif r == 0xF and s == 0 and t == 3:
                    mnemonic = "NOP.N"
                elif r == 0xF and s == 0 and t == 6:
                    mnemonic = "ILL.N"
                    next_pc = self.pc
                    self.state = self.STATE_HALTED
        else:
            b2 = self.iram[off + 2] if off + 2 < self.IRAM_SIZE else 0
            insn24 = b0 | (b1 << 8) | (b2 << 16)
            op0 = insn24 & 0xF
            t = (insn24 >> 4) & 0xF
            s = (insn24 >> 8) & 0xF
            r = (insn24 >> 12) & 0xF
            imm8 = (insn24 >> 16) & 0xFF
            next_pc = self.pc + 3

            if insn24 == 0:
                mnemonic = "ILL"
                next_pc = self.pc
                self.state = self.STATE_HALTED
            elif b0 == 0x36:  # ENTRY as, imm12*8 (BI1 with n=3, m=0 -> exact low byte 0x36)
                imm12 = (insn24 >> 12) & 0xFFF
                old_sp = self.regs[s]
                inc = (self.ps >> 16) & 0x3  # PS.CALLINC
                self._sync_to_ar()
                if inc > 0:
                    self.windowbase = (self.windowbase + inc) & 0xF
                    self.windowstart |= 1 << self.windowbase
                    self._sync_from_ar()
                self.regs[s] = (old_sp - (imm12 << 3)) & 0xFFFFFFFF
                mnemonic = "ENTRY"
            elif op0 == 1:  # L32R at, sym16 (one-extended negative offset, optional LITBASE)
                imm16 = (insn24 >> 8) & 0xFFFF
                off32 = self._sign_extend(((0xFFFF0000 | imm16) << 2) & 0xFFFFFFFF, 32)
                base = (self.litbase & ~0xFFF) if (self.litbase & 1) else ((self.pc + 3) & ~0x3)
                target = (base + off32) & 0xFFFFFFFF
                self.regs[t] = self.read_u32(target)
                mnemonic = "L32R"
            elif op0 == 2:
                if r == 0x0:  # L8UI at, as, imm8
                    addr = (self.regs[s] + imm8) & 0xFFFFFFFF
                    self.regs[t] = self.read_u8(addr)
                    mnemonic = "L8UI"
                elif r == 0x1:  # L16UI at, as, imm8*2
                    addr = (self.regs[s] + (imm8 << 1)) & 0xFFFFFFFF
                    self.regs[t] = self.read_u16(addr)
                    mnemonic = "L16UI"
                elif r == 0x2:  # L32I at, as, imm8*4
                    self.regs[t] = self.read_u32(self.regs[s] + (imm8 << 2))
                    mnemonic = "L32I"
                elif r == 0x4:  # S8I at, as, imm8
                    self.write_u8((self.regs[s] + imm8) & 0xFFFFFFFF, self.regs[t])
                    mnemonic = "S8I"
                elif r == 0x5:  # S16I at, as, imm8*2
                    self.write_u16((self.regs[s] + (imm8 << 1)) & 0xFFFFFFFF, self.regs[t])
                    mnemonic = "S16I"
                elif r == 0x6:  # S32I at, as, imm8*4
                    self.write_u32(self.regs[s] + (imm8 << 2), self.regs[t])
                    mnemonic = "S32I"
                elif r == 0x9:  # L16SI at, as, imm8*2
                    addr = (self.regs[s] + (imm8 << 1)) & 0xFFFFFFFF
                    self.regs[t] = self._sign_extend(self.read_u16(addr), 16) & 0xFFFFFFFF
                    mnemonic = "L16SI"
                elif r == 0xA:  # MOVI at, imm12
                    imm12 = (s << 8) | imm8
                    self.regs[t] = self._sign_extend(imm12, 12) & 0xFFFFFFFF
                    mnemonic = "MOVI"
                elif r == 0xC:  # ADDI at, as, simm8
                    self.regs[t] = (self.regs[s] + self._sign_extend(imm8, 8)) & 0xFFFFFFFF
                    mnemonic = "ADDI"
                elif r == 0xD:  # ADDMI at, as, simm8*256
                    self.regs[t] = (self.regs[s] + (self._sign_extend(imm8, 8) << 8)) & 0xFFFFFFFF
                    mnemonic = "ADDMI"
            elif op0 == 0:
                op1 = (insn24 >> 16) & 0xF
                op2 = (insn24 >> 20) & 0xF
                if op1 == 0 and op2 == 0:
                    if r == 0:
                        if s == 0 and t == 0:
                            mnemonic = "ILL"
                            next_pc = self.pc
                            self.state = self.STATE_HALTED
                        elif t == 8 and s == 0:
                            mnemonic = "RET"
                            target = self.regs[0]
                            if self.IRAM_BASE <= target < self.IRAM_BASE + self.IRAM_SIZE:
                                next_pc = target
                            else:
                                next_pc = self.pc
                                self.state = self.STATE_IDLE
                        elif t == 9 and s == 0:
                            mnemonic = "RETW"
                            raw_a0 = self.regs[0]
                            inc = (raw_a0 >> 30) & 0x3
                            target = (self.pc & 0xC0000000) | (raw_a0 & 0x3FFFFFFF)
                            self._sync_to_ar()
                            if inc > 0:
                                self.windowstart &= ~(1 << self.windowbase)
                                self.windowbase = (self.windowbase - inc) & 0xF
                                self._sync_from_ar()
                            if raw_a0 != 0 and self.IRAM_BASE <= target < self.IRAM_BASE + self.IRAM_SIZE:
                                next_pc = target
                            else:
                                next_pc = self.pc
                                self.state = self.STATE_IDLE
                        elif t == 10:
                            mnemonic = "JX"
                            target = self.regs[s]
                            if self.IRAM_BASE <= target < self.IRAM_BASE + self.IRAM_SIZE:
                                next_pc = target
                        elif t in (12, 13, 14, 15):  # CALLX0 / CALLX4 / CALLX8 / CALLX12
                            inc = t - 12
                            target = self.regs[s]
                            if inc > 0:
                                self.ps = (self.ps & ~0x30000) | (inc << 16)
                                self.regs[inc * 4] = ((inc << 30) | (next_pc & 0x3FFFFFFF)) & 0xFFFFFFFF
                            else:
                                self.regs[0] = next_pc & 0xFFFFFFFF
                            if self.IRAM_BASE <= target < self.IRAM_BASE + self.IRAM_SIZE:
                                next_pc = target
                            mnemonic = ("CALLX0", "CALLX4", "CALLX8", "CALLX12")[inc]
                    elif r == 2 and s == 0:
                        sync_names = {0: "ISYNC", 1: "RSYNC", 2: "ESYNC", 3: "DSYNC", 8: "EXCW", 12: "MEMW", 13: "EXTW", 15: "NOP"}
                        mnemonic = sync_names.get(t, "NOP")
                    elif r == 3 and s == 0:
                        rfe_names = {0: "RFE", 1: "RFUE", 2: "RFDE", 4: "RFWO", 5: "RFWU"}
                        mnemonic = rfe_names.get(t, "RFE")
                    elif r == 4:
                        mnemonic = "BREAK"
                        next_pc = self.pc
                        self.state = self.STATE_HALTED
                    elif r == 5:
                        mnemonic = "SIMCALL" if s == 1 else "SYSCALL"
                    elif r == 6:
                        self.regs[t] = self.ps & 0xFFFFFFFF
                        self.ps = (self.ps & ~0xF) | s
                        mnemonic = "RSIL"
                    elif r == 7:
                        mnemonic = "WAITI"
                        self.ps = (self.ps & ~0xF) | s
                elif op1 == 0:
                    if op2 == 1:  # AND
                        self.regs[r] = (self.regs[s] & self.regs[t]) & 0xFFFFFFFF
                        mnemonic = "AND"
                    elif op2 == 2:  # OR
                        self.regs[r] = (self.regs[s] | self.regs[t]) & 0xFFFFFFFF
                        mnemonic = "OR"
                    elif op2 == 3:  # XOR
                        self.regs[r] = (self.regs[s] ^ self.regs[t]) & 0xFFFFFFFF
                        mnemonic = "XOR"
                    elif op2 == 4:
                        if r == 0:
                            self.sar = self.regs[s] & 0x1F
                            mnemonic = "SSR"
                        elif r == 1:
                            self.sar = (32 - (self.regs[s] & 0x1F)) & 0x3F
                            mnemonic = "SSL"
                        elif r == 2:
                            self.sar = (self.regs[s] & 0x3) << 3
                            mnemonic = "SSA8L"
                        elif r == 3:
                            self.sar = 32 - ((self.regs[s] & 0x3) << 3)
                            mnemonic = "SSA8B"
                        elif r == 4:
                            self.sar = ((t & 1) << 4) | s
                            mnemonic = "SSAI"
                    elif op2 == 6:
                        self.regs[r] = (-self.regs[t]) & 0xFFFFFFFF if s == 0 else abs(self._sign_extend(self.regs[t], 32)) & 0xFFFFFFFF
                        mnemonic = "NEG" if s == 0 else "ABS"
                    elif op2 == 8:  # ADD
                        self.regs[r] = (self.regs[s] + self.regs[t]) & 0xFFFFFFFF
                        mnemonic = "ADD"
                    elif op2 == 9:  # ADDX2
                        self.regs[r] = ((self.regs[s] << 1) + self.regs[t]) & 0xFFFFFFFF
                        mnemonic = "ADDX2"
                    elif op2 == 10:  # ADDX4
                        self.regs[r] = ((self.regs[s] << 2) + self.regs[t]) & 0xFFFFFFFF
                        mnemonic = "ADDX4"
                    elif op2 == 11:  # ADDX8
                        self.regs[r] = ((self.regs[s] << 3) + self.regs[t]) & 0xFFFFFFFF
                        mnemonic = "ADDX8"
                    elif op2 == 12:  # SUB
                        self.regs[r] = (self.regs[s] - self.regs[t]) & 0xFFFFFFFF
                        mnemonic = "SUB"
                    elif op2 == 13:  # SUBX2
                        self.regs[r] = ((self.regs[s] << 1) - self.regs[t]) & 0xFFFFFFFF
                        mnemonic = "SUBX2"
                    elif op2 == 14:  # SUBX4
                        self.regs[r] = ((self.regs[s] << 2) - self.regs[t]) & 0xFFFFFFFF
                        mnemonic = "SUBX4"
                    elif op2 == 15:  # SUBX8
                        self.regs[r] = ((self.regs[s] << 3) - self.regs[t]) & 0xFFFFFFFF
                        mnemonic = "SUBX8"
                elif op1 == 1:  # RST1
                    if op2 in (0, 1):  # SLLI ar, as, sa: source=regs[s], sa=32-{op2[0], t}
                        sa = 32 - (((op2 & 1) << 4) | t)
                        self.regs[r] = ((self.regs[s] & 0xFFFFFFFF) << sa) & 0xFFFFFFFF if sa < 32 else 0
                        mnemonic = "SLLI"
                    elif op2 in (2, 3):  # SRAI ar, at, sa: source=regs[t], sa={op2[0], s}
                        sa = ((op2 & 1) << 4) | s
                        self.regs[r] = (self._sign_extend(self.regs[t], 32) >> sa) & 0xFFFFFFFF
                        mnemonic = "SRAI"
                    elif op2 == 4:  # SRLI ar, at, sa (encoding: t=source reg, s=sa[3:0], r=dest reg)
                        self.regs[r] = (self.regs[t] & 0xFFFFFFFF) >> (s & 0xF)
                        mnemonic = "SRLI"
                    elif op2 == 6:  # XSR at, sr
                        sr = (r << 4) | s
                        old_sr = self._read_sr(sr)
                        self._write_sr(sr, self.regs[t])
                        self.regs[t] = old_sr
                        sr_name = self._SR_NAMES.get(sr)
                        mnemonic = f"XSR.{sr_name}" if sr_name else "XSR"
                    elif op2 == 8:  # SRC
                        hi = self.regs[s] & 0xFFFFFFFF
                        lo = self.regs[t] & 0xFFFFFFFF
                        self.regs[r] = (((hi << 32) | lo) >> (self.sar & 0x1F)) & 0xFFFFFFFF
                        mnemonic = "SRC"
                    elif op2 == 9:  # SRL
                        self.regs[r] = (self.regs[t] & 0xFFFFFFFF) >> (self.sar & 0x1F)
                        mnemonic = "SRL"
                    elif op2 == 10:  # SLL
                        self.regs[r] = ((self.regs[s] & 0xFFFFFFFF) << (32 - (self.sar & 0x3F))) & 0xFFFFFFFF
                        mnemonic = "SLL"
                    elif op2 == 11:  # SRA
                        self.regs[r] = (self._sign_extend(self.regs[t], 32) >> (self.sar & 0x1F)) & 0xFFFFFFFF
                        mnemonic = "SRA"
                    elif op2 == 12:  # MUL16U
                        self.regs[r] = ((self.regs[s] & 0xFFFF) * (self.regs[t] & 0xFFFF)) & 0xFFFFFFFF
                        mnemonic = "MUL16U"
                    elif op2 == 13:  # MUL16S
                        self.regs[r] = (self._sign_extend(self.regs[s], 16) * self._sign_extend(self.regs[t], 16)) & 0xFFFFFFFF
                        mnemonic = "MUL16S"
                elif op1 == 3:  # RST3
                    if op2 == 0:  # RSR at, sr
                        sr = (r << 4) | s
                        self.regs[t] = self._read_sr(sr) & 0xFFFFFFFF
                        sr_name = self._SR_NAMES.get(sr)
                        mnemonic = f"RSR.{sr_name}" if sr_name else "RSR"
                    elif op2 == 1:  # WSR at, sr
                        sr = (r << 4) | s
                        self._write_sr(sr, self.regs[t])
                        sr_name = self._SR_NAMES.get(sr)
                        mnemonic = f"WSR.{sr_name}" if sr_name else "WSR"
                    elif op2 == 2:  # SEXT ar, as, imm4
                        self.regs[r] = self._sign_extend(self.regs[s], t + 8) & 0xFFFFFFFF
                        mnemonic = "SEXT"
                    elif op2 == 8:  # MOVEQZ
                        if self.regs[t] == 0:
                            self.regs[r] = self.regs[s]
                        mnemonic = "MOVEQZ"
                    elif op2 == 9:  # MOVNEZ
                        if self.regs[t] != 0:
                            self.regs[r] = self.regs[s]
                        mnemonic = "MOVNEZ"
                    elif op2 == 10:  # MOVLTZ
                        if self._sign_extend(self.regs[t], 32) < 0:
                            self.regs[r] = self.regs[s]
                        mnemonic = "MOVLTZ"
                    elif op2 == 11:  # MOVGEZ
                        if self._sign_extend(self.regs[t], 32) >= 0:
                            self.regs[r] = self.regs[s]
                        mnemonic = "MOVGEZ"
                elif op1 in (4, 5):  # EXTUI ar, at, shiftimm, maskbits
                    shift = ((op1 & 1) << 4) | s
                    mask = (1 << (op2 + 1)) - 1
                    self.regs[r] = ((self.regs[t] & 0xFFFFFFFF) >> shift) & mask
                    mnemonic = "EXTUI"
            elif op0 == 5:  # CALL0 / CALL4 / CALL8 / CALL12
                inc = t & 3
                off18 = self._sign_extend((insn24 >> 6) & 0x3FFFF, 18) << 2
                target = (((self.pc >> 2) << 2) + off18 + 4) & 0xFFFFFFFF
                if inc > 0:
                    self.ps = (self.ps & ~0x30000) | (inc << 16)
                    self.regs[inc * 4] = ((inc << 30) | (next_pc & 0x3FFFFFFF)) & 0xFFFFFFFF
                else:
                    self.regs[0] = next_pc & 0xFFFFFFFF
                if self.IRAM_BASE <= target < self.IRAM_BASE + self.IRAM_SIZE:
                    next_pc = target
                mnemonic = ("CALL0", "CALL4", "CALL8", "CALL12")[inc]
            elif op0 == 6:
                n = t & 3
                m = (t >> 2) & 3
                if n == 0:  # J offset18
                    off18 = self._sign_extend((insn24 >> 6) & 0x3FFFF, 18)
                    target = (self.pc + off18 + 4) & 0xFFFFFFFF
                    if self.IRAM_BASE <= target < self.IRAM_BASE + self.IRAM_SIZE:
                        next_pc = target
                    mnemonic = "J"
                elif n == 1:  # BRI12: BEQZ / BNEZ / BLTZ / BGEZ
                    imm12 = self._sign_extend((insn24 >> 12) & 0xFFF, 12)
                    sv = self._sign_extend(self.regs[s], 32)
                    cond = (sv == 0, sv != 0, sv < 0, sv >= 0)[m]
                    if cond:
                        target = (self.pc + imm12 + 4) & 0xFFFFFFFF
                        if self.IRAM_BASE <= target < self.IRAM_BASE + self.IRAM_SIZE:
                            next_pc = target
                    mnemonic = ("BEQZ", "BNEZ", "BLTZ", "BGEZ")[m]
                elif n == 2:  # BRI8: BEQI / BNEI / BLTI / BGEI
                    imm8s = self._sign_extend(imm8, 8)
                    sv = self._sign_extend(self.regs[s], 32)
                    c = self._B4CONST[r]
                    cond = (sv == c, sv != c, sv < c, sv >= c)[m]
                    if cond:
                        target = (self.pc + imm8s + 4) & 0xFFFFFFFF
                        if self.IRAM_BASE <= target < self.IRAM_BASE + self.IRAM_SIZE:
                            next_pc = target
                    mnemonic = ("BEQI", "BNEI", "BLTI", "BGEI")[m]
                else:  # BI1 (n == 3)
                    if m == 1:  # BF / BT / LOOP / LOOPNEZ / LOOPGTZ
                        imm8s = self._sign_extend(imm8, 8)
                        target = (self.pc + imm8 + 4) & 0xFFFFFFFF
                        if r == 8:
                            self.lbeg = next_pc
                            self.lend = target
                            self.lcount = (self.regs[s] - 1) & 0xFFFFFFFF
                            mnemonic = "LOOP"
                        elif r == 9:
                            self.lbeg = next_pc
                            self.lend = target
                            self.lcount = (self.regs[s] - 1) & 0xFFFFFFFF
                            if self.regs[s] == 0 and self.IRAM_BASE <= target < self.IRAM_BASE + self.IRAM_SIZE:
                                next_pc = target
                            mnemonic = "LOOPNEZ"
                        elif r == 10:
                            self.lbeg = next_pc
                            self.lend = target
                            self.lcount = (self.regs[s] - 1) & 0xFFFFFFFF
                            if self._sign_extend(self.regs[s], 32) <= 0 and self.IRAM_BASE <= target < self.IRAM_BASE + self.IRAM_SIZE:
                                next_pc = target
                            mnemonic = "LOOPGTZ"
                        else:
                            br = self.special_regs.get(4, 0)
                            bit = (br >> s) & 1
                            want = 1 if r == 1 else 0
                            if bit == want:
                                t2 = (self.pc + imm8s + 4) & 0xFFFFFFFF
                                if self.IRAM_BASE <= t2 < self.IRAM_BASE + self.IRAM_SIZE:
                                    next_pc = t2
                            mnemonic = "BT" if r == 1 else "BF"
                    elif m == 2:  # BLTUI
                        imm8s = self._sign_extend(imm8, 8)
                        if (self.regs[s] & 0xFFFFFFFF) < self._B4CONSTU[r]:
                            target = (self.pc + imm8s + 4) & 0xFFFFFFFF
                            if self.IRAM_BASE <= target < self.IRAM_BASE + self.IRAM_SIZE:
                                next_pc = target
                        mnemonic = "BLTUI"
                    elif m == 3:  # BGEUI
                        imm8s = self._sign_extend(imm8, 8)
                        if (self.regs[s] & 0xFFFFFFFF) >= self._B4CONSTU[r]:
                            target = (self.pc + imm8s + 4) & 0xFFFFFFFF
                            if self.IRAM_BASE <= target < self.IRAM_BASE + self.IRAM_SIZE:
                                next_pc = target
                        mnemonic = "BGEUI"
            elif op0 == 7:  # RRR / BRI8 branches
                imm8s = self._sign_extend(imm8, 8)
                vs, vt = self.regs[s] & 0xFFFFFFFF, self.regs[t] & 0xFFFFFFFF
                ss, st = self._sign_extend(vs, 32), self._sign_extend(vt, 32)
                cond = False
                if r == 0:
                    cond, mnemonic = (vs & vt) == 0, "BNONE"
                elif r == 1:
                    cond, mnemonic = vs == vt, "BEQ"
                elif r == 2:
                    cond, mnemonic = ss < st, "BLT"
                elif r == 3:
                    cond, mnemonic = vs < vt, "BLTU"
                elif r == 4:
                    cond, mnemonic = (~vs & vt) == 0, "BALL"
                elif r == 5:
                    cond, mnemonic = (vs & (1 << (vt & 31))) == 0, "BBC"
                elif r in (6, 7):
                    bit = ((r & 1) << 4) | t
                    cond, mnemonic = (vs & (1 << bit)) == 0, "BBCI"
                elif r == 8:
                    cond, mnemonic = (vs & vt) != 0, "BANY"
                elif r == 9:
                    cond, mnemonic = vs != vt, "BNE"
                elif r == 10:
                    cond, mnemonic = ss >= st, "BGE"
                elif r == 11:
                    cond, mnemonic = vs >= vt, "BGEU"
                elif r == 12:
                    cond, mnemonic = (~vs & vt) != 0, "BNALL"
                elif r == 13:
                    cond, mnemonic = (vs & (1 << (vt & 31))) != 0, "BBS"
                elif r in (14, 15):
                    bit = ((r & 1) << 4) | t
                    cond, mnemonic = (vs & (1 << bit)) != 0, "BBSI"
                if cond:
                    target = (self.pc + imm8s + 4) & 0xFFFFFFFF
                    if self.IRAM_BASE <= target < self.IRAM_BASE + self.IRAM_SIZE:
                        next_pc = target

        if self.state == self.STATE_RUNNING and self.lcount > 0 and next_pc == self.lend:
            self.lcount -= 1
            next_pc = self.lbeg
        self.pc = next_pc

        self.real_instructions_retired += 1
        self.instructions_executed += 1
        self.cycles_executed += 2
        self.last_decoded_mnemonic = mnemonic
        return mnemonic

    def upload_segment(self, dest_addr: int, data: bytes) -> int:
        """Accept a firmware-uploaded binary segment into IRAM (@0x40000000) or DRAM (@0x3FFE0000)."""
        if not data:
            return 0
        if self.IRAM_BASE <= dest_addr < self.IRAM_BASE + self.IRAM_SIZE:
            off = dest_addr - self.IRAM_BASE
            n = min(len(data), self.IRAM_SIZE - off)
            self.iram[off : off + n] = data[:n]
            self.iram_uploaded_bytes += n
            self.state = self.STATE_READY
        elif self.DRAM_BASE <= dest_addr < self.DRAM_BASE + self.DRAM_SIZE:
            off = dest_addr - self.DRAM_BASE
            n = min(len(data), self.DRAM_SIZE - off)
            self.dram[off : off + n] = data[:n]
            self.dram_uploaded_bytes += n
        else:
            return 0

        self.fw_upload_count += 1
        self.upload_log.append((dest_addr, n))
        return n

    def release_reset(self, initial_steps: int = 16) -> None:
        """Transition core to RUNNING and start executing from the hardware reset vector."""
        self.launched_by_fw = True
        self.state = self.STATE_RUNNING
        self.vecbase = self.VECBASE
        self.pc = self.RESET_VECTOR
        self.ps = 0x0000001F
        self.windowbase = 0
        self.windowstart = 1
        self.special_regs[72] = 0
        self.special_regs[73] = 1
        self.special_regs[230] = self.ps
        self.special_regs[231] = self.vecbase
        self.regs[1] = self.DRAM_BASE + self.DRAM_SIZE - 0x100
        self._sync_to_ar()
        if initial_steps > 0:
            self.step(initial_steps)

    def load_binaries(self, iram_path: str, dram_path: Optional[str] = None) -> bool:
        """Load firmware binaries into IRAM and DRAM."""
        if os.path.exists(iram_path):
            with open(iram_path, "rb") as f:
                data = f.read()
            size = min(len(data), self.IRAM_SIZE)
            self.iram[:size] = data[:size]
            self.state = self.STATE_READY
            self.vecbase = self.VECBASE
            self.pc = self.IRAM_BASE

        if dram_path and os.path.exists(dram_path):
            with open(dram_path, "rb") as f:
                data = f.read()
            size = min(len(data), self.DRAM_SIZE)
            self.dram[:size] = data[:size]

        return self.state == self.STATE_READY

    def step(self, count: int = 1):
        """Execute real Xtensa instructions if loaded at PC, else advance simulated cycles."""
        if self.state in (self.STATE_READY, self.STATE_IDLE, self.STATE_RUNNING):
            self.state = self.STATE_RUNNING
            for _ in range(count):
                if self.state != self.STATE_RUNNING:
                    break
                off = self.pc - self.IRAM_BASE
                if 0 <= off < self.IRAM_SIZE - 3 and self.iram[off : off + 3] != b"\x00\x00\x00":
                    self.decode_and_step()
                else:
                    self.instructions_executed += 1
                    self.cycles_executed += 2
                    self.pc = self.IRAM_BASE + ((self.pc - self.IRAM_BASE + 3) % self.IRAM_SIZE)

    def handle_c2c_word(self, word: int) -> Optional[int]:
        """Process incoming 32-bit C2C mailbox word. Default echo with ACK."""
        return (word ^ 0xA5A50000) & 0xFFFFFFFF

    def handle_c2c_command(self, cmd: int, payload: List[int]) -> List[int]:
        """Process structured C2C command packet and trigger Xtensa MMIO doorbell ACK."""
        self.write_u32(0x3FFE8010, cmd & 0xFFFFFFFF)
        self.write_u32(0x3FFE8014, payload[0] & 0xFFFFFFFF if payload else 0)
        self.step(4)
        self.write_u32(0x3FFE8000, 0x00020000 | (cmd & 0xFF))
        return [0x00000000] # Default Success ACK

    def get_status(self) -> Dict[str, Any]:
        """Return core status."""
        return {
            "name": self.name,
            "core_id": self.core_id,
            "state": self.state,
            "pc": f"0x{self.pc:08X}",
            "instructions": self.instructions_executed,
            "cycles": self.cycles_executed,
            "iram_loaded": any(self.iram),
            "dram_loaded": any(self.dram),
            "fw_upload_count": self.fw_upload_count,
            "iram_uploaded_bytes": self.iram_uploaded_bytes,
            "dram_uploaded_bytes": self.dram_uploaded_bytes,
            "launched_by_fw": self.launched_by_fw,
            "real_instructions_retired": self.real_instructions_retired,
            "last_decoded_mnemonic": self.last_decoded_mnemonic,
            "mmio_writes_count": len(self.mmio_writes),
        }


class Iob0Coprocessor(XtensaCore):
    """
    IOB0 Coprocessor (Input/Output Bridge 0).
    Controls SATA 3.0 HBA storage link, HDMI transmitter, and STACCELERO SPI accelerometer.
    """

    def __init__(self):
        super().__init__("IOB0", 0)

        # 1. SATA 3.0 HBA Subsystem
        self.sata_link_speed_gbps = 6.0   # SATA 3.0 (6 Gbps)
        self.sata_link_up = True
        self.sata_port_cmd = 0x00010001   # Start & Active
        self.sata_dma_frames_written = 0
        self.sata_bytes_transferred = 0

        # 2. HDMI 1080p Video Transmitter
        self.hdmi_connected = True
        self.hdmi_resolution = (1920, 1080)
        self.hdmi_fps = 60.0
        self.hdmi_hdcp_authenticated = True
        self.hdmi_mode = "CLEAN"  # Options: "CLEAN", "BROADCAST_TALLY", "FRAME_GUIDES"
        self.hdmi_frames_rendered = 0

        # 3. STACCELERO SPI Accelerometer
        self.accel_x = 0.02
        self.accel_y = 0.01
        self.accel_z = 0.98

    def set_accelerometer(self, x: float, y: float, z: float):
        """Set accelerometer force vector in g-force."""
        self.accel_x = float(x)
        self.accel_y = float(y)
        self.accel_z = float(z)

    def get_tilt_angles(self) -> Tuple[float, float, bool]:
        """
        Return (pitch_deg, roll_deg, is_level).
        Feeds the RedUi horizon level assist.
        """
        pitch = math.atan2(self.accel_y, math.sqrt(self.accel_x**2 + self.accel_z**2)) * (180.0 / math.pi)
        roll = math.atan2(-self.accel_x, self.accel_z) * (180.0 / math.pi)
        is_level = abs(pitch) < 1.0 and abs(roll) < 1.0
        return (round(pitch, 1), round(roll, 1), is_level)

    def record_frame_dma(self, frame_size_bytes: int):
        """Simulate high-speed SATA DMA frame write to RED MINI-MAG."""
        self.sata_dma_frames_written += 1
        self.sata_bytes_transferred += frame_size_bytes
        self.step(50)

    def set_hdmi_mode(self, mode: str):
        """Set HDMI output overlay mode: 'CLEAN', 'BROADCAST_TALLY', or 'FRAME_GUIDES'."""
        m = mode.strip().upper()
        if m in ("CLEAN", "BROADCAST_TALLY", "FRAME_GUIDES"):
            self.hdmi_mode = m

    def handle_c2c_command(self, cmd: int, payload: List[int]) -> List[int]:
        """Handle C2C storage or display commands."""
        super().handle_c2c_command(cmd, payload)
        if cmd == 0x10: # Query SATA Status
            return [0x01 if self.sata_link_up else 0x00, self.sata_dma_frames_written]
        elif cmd == 0x20: # Query Tilt
            pitch, roll, level = self.get_tilt_angles()
            return [int(pitch * 10), int(roll * 10), 1 if level else 0]
        elif cmd == 0x26: # Monitor Pipeline Config
            mode_flag = payload[1] if len(payload) > 1 else 0
            if mode_flag == 1:
                self.hdmi_mode = "BROADCAST_TALLY"
            elif mode_flag == 2:
                self.hdmi_mode = "FRAME_GUIDES"
            else:
                self.hdmi_mode = "CLEAN"
            return [0x00000000]
        return [0x00]

    def get_status(self) -> Dict[str, Any]:
        base = super().get_status()
        pitch, roll, level = self.get_tilt_angles()
        base.update({
            "sata": {
                "link_up": self.sata_link_up,
                "speed_gbps": self.sata_link_speed_gbps,
                "frames_written": self.sata_dma_frames_written,
                "mb_transferred": round(self.sata_bytes_transferred / (1024 * 1024), 2)
            },
            "hdmi": {
                "connected": self.hdmi_connected,
                "resolution": f"{self.hdmi_resolution[0]}x{self.hdmi_resolution[1]} @ {int(self.hdmi_fps)}Hz",
                "hdcp": self.hdmi_hdcp_authenticated,
                "mode": self.hdmi_mode,
                "frames_rendered": self.hdmi_frames_rendered
            },
            "accelerometer": {
                "pitch_deg": pitch,
                "roll_deg": roll,
                "is_level": level,
                "vector": [round(self.accel_x, 2), round(self.accel_y, 2), round(self.accel_z, 2)]
            }
        })
        return base


class Iob1Coprocessor(XtensaCore):
    """
    IOB1 Coprocessor (Sensor Calibration Engine).
    Executes black shading dark-level calibration, defect pixel table lookups, and Bayer green alignment.
    """

    def __init__(self):
        super().__init__("IOB1", 1)

        # Calibration state
        self.is_calibrating = False
        self.cal_progress = 1.0
        self.calibrated_temp_c = 39.0
        self.calibrated_exposure = "1/48"
        self.cal_map_count = 3

        # Defect pixel defect maps (Factory & User)
        self.factory_defects: List[Tuple[int, int]] = [(1024, 768), (2048, 1152), (3072, 1536)]
        self.user_defects: List[Tuple[int, int]] = []
        self.pixels_corrected_total = 0

    def run_black_shading(self, sensor_temp_c: float = 39.0, exposure: str = "1/48") -> Dict[str, Any]:
        """
        Execute full sensor dark-level calibration.
        Analyzes dark current slope and generates calibration map.
        """
        self.is_calibrating = True
        self.cal_progress = 0.0
        self.step(1500)

        # Discover 2 user hot pixels during thermal analyze_slope
        self.user_defects = [(1536, 920), (2800, 1400)]
        self.calibrated_temp_c = sensor_temp_c
        self.calibrated_exposure = exposure
        self.cal_progress = 1.0
        self.is_calibrating = False

        return {
            "status": "CALIBRATED",
            "target_temp_c": self.calibrated_temp_c,
            "target_exposure": self.calibrated_exposure,
            "defects_masked": len(self.factory_defects) + len(self.user_defects),
            "cal_map": f"cal_{int(sensor_temp_c)}c_exp{exposure.replace('/', '_')}.cal"
        }

    def process_sensor_frame(self, width: int, height: int) -> int:
        """Simulate real-time defective pixel replacement and Bayer green alignment."""
        total_defects = len(self.factory_defects) + len(self.user_defects)
        self.pixels_corrected_total += total_defects
        self.step(100)
        return total_defects

    def handle_c2c_command(self, cmd: int, payload: List[int]) -> List[int]:
        """Handle C2C black shading calibration commands."""
        super().handle_c2c_command(cmd, payload)
        if cmd == 0x30:  # Trigger Black Shading
            t_c = payload[0] if payload else 39
            res = self.run_black_shading(float(t_c))
            return [0x01, res["defects_masked"]]
        return [0x00]

    def get_status(self) -> Dict[str, Any]:
        base = super().get_status()
        base.update({
            "black_shading": {
                "calibrated": not self.is_calibrating,
                "target_temp_c": self.calibrated_temp_c,
                "target_exposure": self.calibrated_exposure,
                "progress": self.cal_progress
            },
            "defect_tables": {
                "factory_defects": len(self.factory_defects),
                "user_defects": len(self.user_defects),
                "pixels_corrected": self.pixels_corrected_total
            }
        })
        return base


class IspCoprocessor(XtensaCore):
    """
    Image Signal Processor (ISP1 & ISP2).
    Dual high-performance coprocessors executing REDCODE Discrete Wavelet Transform (DWT),
    component sub-band slicing (G1/B/R/G2), and DDR self-training.
    """

    RESET_VECTOR = 0x40001000

    def __init__(self, core_id: int = 2):
        name = f"ISP{core_id - 1}"
        super().__init__(name, core_id)

        self.ddr_training_passed = True
        self.wavelet_compression_ratio = "8:1"
        self.frames_compressed = 0
        self.wavelet_dwt_levels = 3

    def compress_frame(self, raw_bytes: bytes, ratio: str = "8:1") -> Dict[str, Any]:
        """
        Simulate REDCODE Discrete Wavelet Transform compression.
        Splits Bayer raw data into 4 sub-bands (G1, B, R, G2) and generates CRC32.
        """
        self.wavelet_compression_ratio = ratio
        ratio_int = int(ratio.split(":")[0]) if ":" in ratio else 8
        compressed_size = max(64, len(raw_bytes) // ratio_int)

        # Component slice sub-bands
        slice_crcs = {
            "G1": zlib.crc32(b"G1" + raw_bytes[:100]) & 0xFFFFFFFF,
            "B": zlib.crc32(b"B" + raw_bytes[100:200]) & 0xFFFFFFFF,
            "R": zlib.crc32(b"R" + raw_bytes[200:300]) & 0xFFFFFFFF,
            "G2": zlib.crc32(b"G2" + raw_bytes[300:400]) & 0xFFFFFFFF,
        }

        self.frames_compressed += 1
        self.step(200)

        return {
            "compressed_size_bytes": compressed_size,
            "ratio": ratio,
            "dwt_levels": self.wavelet_dwt_levels,
            "slice_crcs": slice_crcs,
            "crc32": zlib.crc32(raw_bytes[:compressed_size]) & 0xFFFFFFFF
        }

    def get_status(self) -> Dict[str, Any]:
        base = super().get_status()
        base.update({
            "ddr_training": "PASS (Modified SCL V2)",
            "compression_ratio": self.wavelet_compression_ratio,
            "frames_compressed": self.frames_compressed,
            "dwt_levels": self.wavelet_dwt_levels
        })
        return base
