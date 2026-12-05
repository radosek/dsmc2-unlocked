"""
DSMC2 Sidekick MCU (``sidehd.1.bin``) + Downstream FlatUI RGB Display MCU (``flatui.1.bin``).

Models the reverse-engineered two-MCU Side Handle hardware architecture:
  1. **Sidekick MCU** (STM32F303, ``sidehd.1.bin``):
     - Flash: 256 KB @ ``0x08000000``, app linked @ ``0x08020000`` (initial SP ``0x200048E0``,
       Reset handler ``0x0802019D`` after the 22-byte RED container header)
     - SRAM: 40 KB @ ``0x20000000``
     - Peripherals: ``USART1`` (``0x40013800``, 230400 8N1 camera link),
       ``USART2`` (``0x40004400``, FlatUI downstream relay), and
       ``GPIOA`` (``0x48000000``, polled quadrature scroll wheel + key switches).
     - **No on-chip display** (no SPI/I2C OLED controller on Sidekick).
     - Camera wire protocol: ASCII ``#$SIDEHD:C|S:<cmd>:<args>:`` (``SMWHO``, ``SMVER``,
       ``KEYCODE``, ``FUILCD``, ``FUIBRTAK``) — NOT RCP2.
  2. **FlatUI Display MCU** (separate STM32F303, ``flatui.1.bin``):
     - App linked @ ``0x08020000`` (initial SP ``0x20000400``, Reset handler ``0x0802019D``)
     - Peripherals: GPIO (``0x48000000``) + SPI display interface driving a
       **160x128 RGB OLED** (SSD1351/SEPS525-class registers; planar 2/3-bit -> gamma LUT -> RGB565).
     - Receives ``#$FUI:C:FUILCD:...`` display frames over ``USART2`` from the Sidekick MCU
       and answers with ``#$FUI:S:FUILCDAK:`` / ``#$FUI:S:FUIBRTAK:``.

Note: Key/rotary injection also includes an optional behavioral host-side telemetry shortcut
against ``cam.rcp.state`` when attached so UI changes can be exercised before full Cortex-M
co-simulation of ``sidehd.1.bin`` / ``flatui.1.bin`` is enabled. The wire buffers
(``tx_frames``, ``usart1_tx``, ``usart2_tx``) strictly emit ``#$SIDEHD`` / ``#$FUI`` ASCII frames.
"""

import io
import struct
from collections import deque
from typing import Any, Deque, Dict, List, Optional, Tuple
from PIL import Image


# Compact 5x7 uppercase/digit bitmap font for legible 160x128 FlatUI RGB OLED rendering.
_FONT_5X7: Dict[str, Tuple[int, ...]] = {
    " ": (0x00, 0x00, 0x00, 0x00, 0x00),
    "-": (0x08, 0x08, 0x08, 0x08, 0x08),
    ":": (0x00, 0x36, 0x36, 0x00, 0x00),
    "/": (0x20, 0x10, 0x08, 0x04, 0x02),
    ".": (0x00, 0x60, 0x60, 0x00, 0x00),
    "%": (0x23, 0x13, 0x08, 0x64, 0x62),
    "0": (0x3E, 0x51, 0x49, 0x45, 0x3E),
    "1": (0x00, 0x42, 0x7F, 0x40, 0x00),
    "2": (0x42, 0x61, 0x51, 0x49, 0x46),
    "3": (0x21, 0x41, 0x45, 0x4B, 0x31),
    "4": (0x18, 0x14, 0x12, 0x7F, 0x10),
    "5": (0x27, 0x45, 0x45, 0x45, 0x39),
    "6": (0x3C, 0x4A, 0x49, 0x49, 0x30),
    "7": (0x01, 0x71, 0x09, 0x05, 0x03),
    "8": (0x36, 0x49, 0x49, 0x49, 0x36),
    "9": (0x06, 0x49, 0x49, 0x29, 0x1E),
    "A": (0x7E, 0x11, 0x11, 0x11, 0x7E),
    "B": (0x7F, 0x49, 0x49, 0x49, 0x36),
    "C": (0x3E, 0x41, 0x41, 0x41, 0x22),
    "D": (0x7F, 0x41, 0x41, 0x22, 0x1C),
    "E": (0x7F, 0x49, 0x49, 0x49, 0x41),
    "F": (0x7F, 0x09, 0x09, 0x09, 0x01),
    "G": (0x3E, 0x41, 0x49, 0x49, 0x7A),
    "H": (0x7F, 0x08, 0x08, 0x08, 0x7F),
    "I": (0x00, 0x41, 0x7F, 0x41, 0x00),
    "K": (0x7F, 0x08, 0x14, 0x22, 0x41),
    "L": (0x7F, 0x40, 0x40, 0x40, 0x40),
    "M": (0x7F, 0x02, 0x0C, 0x02, 0x7F),
    "N": (0x7F, 0x04, 0x08, 0x10, 0x7F),
    "O": (0x3E, 0x41, 0x41, 0x41, 0x3E),
    "P": (0x7F, 0x09, 0x09, 0x09, 0x06),
    "R": (0x7F, 0x09, 0x19, 0x29, 0x46),
    "S": (0x46, 0x49, 0x49, 0x49, 0x31),
    "T": (0x01, 0x01, 0x7F, 0x01, 0x01),
    "U": (0x3F, 0x40, 0x40, 0x40, 0x3F),
    "V": (0x1F, 0x20, 0x40, 0x20, 0x1F),
    "W": (0x3F, 0x40, 0x38, 0x40, 0x3F),
    "X": (0x63, 0x14, 0x08, 0x14, 0x63),
    "Y": (0x07, 0x08, 0x70, 0x08, 0x07),
}


def _rgb888_to_rgb565(r: int, g: int, b: int) -> int:
    return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | ((b & 0xF8) >> 3)


class FlatUiDisplay:
    """Downstream FlatUI STM32F303 display controller (``flatui.1.bin``) + 160x128 RGB OLED."""

    FLASH_BASE = 0x08000000
    FLASH_SIZE = 256 * 1024
    APP_FLASH_BASE = 0x08020000
    APP_RESET_HANDLER = 0x0802019D
    SRAM_BASE = 0x20000000
    SRAM_SIZE = 32 * 1024
    INITIAL_SP = 0x20000400

    SPI1_BASE = 0x40013000
    SPI2_BASE = 0x40003800
    GPIOA_BASE = 0x48000000

    OLED_WIDTH = 160
    OLED_HEIGHT = 128
    PANEL_CONTROLLER = "SSD1351/SEPS525-class RGB565"

    def __init__(self):
        self.name = "DSMC2_FLATUI"
        self.mcu_arch = "ARM_CORTEX_M4_STM32F303"
        self.brightness = 100
        # 8-entry gamma LUT for planar 2/3-bit FlatUI glyphs -> RGB565 colors
        self.gamma_lut: Tuple[Tuple[int, int, int], ...] = (
            (0, 0, 0),
            (40, 44, 52),
            (92, 108, 128),
            (180, 196, 210),
            (255, 255, 255),
            (0, 210, 235),
            (240, 168, 36),
            (235, 52, 52),
        )
        # SEPS525 / SSD1351-style controller register snapshot
        self.panel_regs: Dict[int, int] = {
            0x04: 0x00,  # OSC_CTL active
            0x06: 0x00,  # DISP_ON
            0x14: 0x01,  # RGB_IF / 16-bit 565
            0x17: 0x00,  # X1_ADDR
            0x18: self.OLED_WIDTH - 1,  # X2_ADDR
            0x19: 0x00,  # Y1_ADDR
            0x1A: self.OLED_HEIGHT - 1,  # Y2_ADDR
        }
        self.framebuffer_rgb565 = bytearray(self.OLED_WIDTH * self.OLED_HEIGHT * 2)
        self.rgb_framebuffer = bytearray(self.OLED_WIDTH * self.OLED_HEIGHT * 3)
        self.rx_frames: Deque[str] = deque(maxlen=64)
        self.tx_frames: Deque[str] = deque(maxlen=64)

    def _set_pixel_rgb(self, x: int, y: int, rgb: Tuple[int, int, int]) -> None:
        if not (0 <= x < self.OLED_WIDTH and 0 <= y < self.OLED_HEIGHT):
            return
        idx = y * self.OLED_WIDTH + x
        r, g, b = rgb
        self.rgb_framebuffer[idx * 3 : idx * 3 + 3] = bytes((r, g, b))
        struct.pack_into("<H", self.framebuffer_rgb565, idx * 2, _rgb888_to_rgb565(r, g, b))

    def _draw_text(self, x: int, y: int, text: str, lut_idx: int = 4, scale: int = 1) -> None:
        rgb = self.gamma_lut[lut_idx % len(self.gamma_lut)]
        cursor_x = x
        for ch in text.upper():
            glyph = _FONT_5X7.get(ch, _FONT_5X7[" "])
            for gx, col_bits in enumerate(glyph):
                for gy in range(7):
                    if (col_bits >> gy) & 1:
                        for sy in range(scale):
                            for sx in range(scale):
                                self._set_pixel_rgb(cursor_x + gx * scale + sx, y + gy * scale + sy, rgb)
            cursor_x += 6 * scale

    def render_status(self, telemetry: Dict[str, Any], active_page: str) -> bytearray:
        """Render camera telemetry into the 160x128 RGB565 + RGB888 FlatUI framebuffer."""
        w, h = self.OLED_WIDTH, self.OLED_HEIGHT
        self.framebuffer_rgb565[:] = b"\x00" * (w * h * 2)
        self.rgb_framebuffer[:] = b"\x00" * (w * h * 3)

        border_lut = 7 if telemetry.get("recording") else 2
        border_rgb = self.gamma_lut[border_lut]
        for x in range(w):
            self._set_pixel_rgb(x, 0, border_rgb)
            self._set_pixel_rgb(x, h - 1, border_rgb)
        for y in range(h):
            self._set_pixel_rgb(0, y, border_rgb)
            self._set_pixel_rgb(w - 1, y, border_rgb)

        rec_tag = "REC" if telemetry.get("recording") else "STBY"
        self._draw_text(8, 8, f"{rec_tag} {active_page}", lut_idx=7 if telemetry.get("recording") else 5, scale=2)
        self._draw_text(8, 34, f"FPS {telemetry.get('fps', '24.00')}", lut_idx=4, scale=2)
        self._draw_text(8, 58, f"ISO {telemetry.get('iso', 800)}", lut_idx=6, scale=2)
        self._draw_text(8, 82, f"WB {telemetry.get('kelvin', 5600)}K", lut_idx=5, scale=2)
        self._draw_text(
            8,
            108,
            f"BAT:{telemetry.get('battery_pct', 92)}% SSD:{telemetry.get('media_pct', 84)}%",
            lut_idx=3,
            scale=1,
        )
        return self.rgb_framebuffer

    def handle_frame(self, frame: str, telemetry: Dict[str, Any], active_page: str) -> str:
        """Process a downstream ``#$FUI:C:...`` display/brightness frame from Sidekick USART2."""
        self.rx_frames.append(frame)
        parts = frame.strip(":").split(":")
        cmd = parts[2] if len(parts) > 2 else "FUILCD"
        if cmd == "FUIBRT" and len(parts) > 3 and parts[3].isdigit():
            self.brightness = max(0, min(100, int(parts[3])))
            ack = "#$FUI:S:FUIBRTAK:"
        elif cmd == "SMWHO":
            ack = "#$FUI:S:SMWHO:fui:"
        elif cmd == "SMVER":
            ack = "#$FUI:S:SMVER:0:1:"
        else:
            self.render_status(telemetry, active_page)
            ack = "#$FUI:S:FUILCDAK:"
        self.tx_frames.append(ack)
        return ack

    def lit_pixels(self) -> int:
        buf = self.framebuffer_rgb565
        return sum(1 for i in range(0, len(buf), 2) if buf[i] != 0 or buf[i + 1] != 0)

    def render_oled_png_bytes(self) -> bytes:
        """Encode the 160x128 RGB OLED framebuffer as PNG bytes."""
        img = Image.frombytes("RGB", (self.OLED_WIDTH, self.OLED_HEIGHT), bytes(self.rgb_framebuffer))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()


class SidekickMcu:
    """RE-grounded RED Sidekick STM32F303 MCU (``sidehd.1.bin``) + USART2 FlatUI display relay."""

    FLASH_BASE = 0x08000000
    FLASH_SIZE = 256 * 1024
    APP_FLASH_BASE = 0x08020000
    APP_RESET_HANDLER = 0x0802019D
    SRAM_BASE = 0x20000000
    SRAM_SIZE = 40 * 1024
    INITIAL_SP = 0x200048E0

    # Peripherals observed in sidehd.1.bin (no SPI/I2C display on Sidekick itself)
    USART1_BASE = 0x40013800  # 230400 8N1 camera host link
    USART2_BASE = 0x40004400  # FlatUI downstream link
    GPIOA_BASE = 0x48000000   # Polled quadrature scroll wheel & key switches
    UART_BAUD = 230400

    # Preserved display geometry aliases pointing at the attached FlatUI panel
    OLED_WIDTH = FlatUiDisplay.OLED_WIDTH
    OLED_HEIGHT = FlatUiDisplay.OLED_HEIGHT

    BUTTONS = (
        "MENU",
        "BACK",
        "ENTER",
        "ROTARY_CW",
        "ROTARY_CCW",
        "USER_A",
        "USER_B",
        "USER_C",
        "USER_D",
    )
    KEYCODES: Dict[str, int] = {
        "MENU": 0x01,
        "BACK": 0x02,
        "ENTER": 0x03,
        "ROTARY_CW": 0x10,
        "ROTARY_CCW": 0x11,
        "USER_A": 0x20,
        "USER_B": 0x21,
        "USER_C": 0x22,
        "USER_D": 0x23,
    }
    _QUADRATURE_GRAY = (0b00, 0b01, 0b11, 0b10)
    MENU_PAGES = ("MAIN", "ISO", "SHUTTER", "KELVIN")
    ISO_STEPS = (250, 320, 400, 500, 640, 800, 1000, 1280, 1600, 2000, 2500, 3200)

    def __init__(self):
        self.name = "DSMC2_SIDEKICK"
        self.mcu_arch = "ARM_CORTEX_M4_STM32F303"
        self.flash = bytearray(self.FLASH_SIZE)
        self.sram = bytearray(self.SRAM_SIZE)
        # Seed STM32F303 app vector table at 0x08020000 matching sidehd.1.bin
        app_off = self.APP_FLASH_BASE - self.FLASH_BASE
        struct.pack_into("<II", self.flash, app_off, self.INITIAL_SP, self.APP_RESET_HANDLER)
        self.pc = self.APP_RESET_HANDLER & ~1
        self.cycles = 0
        self.connected = True
        self.state = "RUNNING"

        self.gpioa_idr = 0x0000
        self._quad_idx = 0
        self.button_history: List[str] = []
        self.usart1_tx: Deque[str] = deque(maxlen=64)
        self.usart1_rx: Deque[str] = deque(maxlen=64)
        self.usart2_tx: Deque[str] = deque(maxlen=64)
        # Keep tx_frames/rx_frames aliases for callers inspecting serial traffic
        self.tx_frames = self.usart1_tx
        self.rx_frames = self.usart1_rx
        self.last_sidehd_frame: Optional[str] = None
        self._camera = None

        self.flatui = FlatUiDisplay()
        self.framebuffer = self.flatui.rgb_framebuffer

        self.menu_page_idx = 0
        self.telemetry: Dict[str, Any] = {
            "fps": "24.00",
            "shutter": "1/48",
            "iso": 800,
            "kelvin": 5600,
            "battery_pct": 92,
            "media_pct": 84,
            "recording": False,
        }
        self.flatui.render_status(self.telemetry, self.active_page)

    @property
    def active_page(self) -> str:
        return self.MENU_PAGES[self.menu_page_idx % len(self.MENU_PAGES)]

    def step(self, cycles: int = 100) -> None:
        """Advance Sidekick MCU execution cycles."""
        self.cycles += max(1, int(cycles))

    def attach_camera(self, cam) -> None:
        """Bind Sidekick behavioral host telemetry sync to ``Dsmc2Camera``."""
        self._camera = cam
        self.sync_from_camera(cam)

    def handle_camera_frame(self, frame: str) -> str:
        """Handle an incoming ASCII ``#$SIDEHD:C:<cmd>:<args>:`` frame on USART1."""
        self.usart1_rx.append(frame)
        parts = frame.strip(":").split(":")
        cmd = parts[2] if len(parts) > 2 else ""
        if cmd == "SMWHO":
            resp = "#$SIDEHD:S:SMWHO:SIDEHD:"
        elif cmd == "SMVER":
            resp = "#$SIDEHD:S:SMVER:1:0:"
        elif cmd.startswith("FUILCD") or cmd.startswith("FUIBRT"):
            fui_frame = frame.replace("#$SIDEHD:", "#$FUI:", 1)
            self.usart2_tx.append(fui_frame)
            resp = self.flatui.handle_frame(fui_frame, self.telemetry, self.active_page)
        else:
            resp = f"#$SIDEHD:S:{cmd or 'ERR'}:OK:"
        self.usart1_tx.append(resp)
        self.last_sidehd_frame = resp
        return resp

    def _emit_flatui_refresh(self) -> str:
        """Relay a ``#$FUI:C:FUILCD:...`` frame over USART2 to the downstream FlatUI MCU."""
        fui_frame = (
            f"#$FUI:C:FUILCD:{self.active_page}:"
            f"{self.telemetry['iso']}:{self.telemetry['kelvin']}:"
        )
        self.usart2_tx.append(fui_frame)
        return self.flatui.handle_frame(fui_frame, self.telemetry, self.active_page)

    def press_button(self, button: str) -> Dict[str, Any]:
        """Inject a Sidekick button/rotary event (emits ``#$SIDEHD:S:KEYCODE:`` + relays FlatUI)."""
        btn = button.strip().upper()
        if btn not in self.BUTTONS:
            raise ValueError(f"Unknown Sidekick button: {button}")
        self.button_history.append(btn)
        self.step(250)

        keycode = self.KEYCODES[btn]
        if btn == "ROTARY_CW":
            self._quad_idx = (self._quad_idx + 1) & 3
        elif btn == "ROTARY_CCW":
            self._quad_idx = (self._quad_idx - 1) & 3
        self.gpioa_idr = (self._QUADRATURE_GRAY[self._quad_idx] & 0x3) | ((keycode & 0x3F) << 2)

        # Emitted hardware wire frame on USART1 (230400 8N1)
        wire_frame = f"#$SIDEHD:S:KEYCODE:{keycode}:"
        self.last_sidehd_frame = wire_frame
        self.usart1_tx.append(wire_frame)

        if self._camera is not None:
            uarts = getattr(self._camera, "uarts", None)
            if isinstance(uarts, dict) and 3 in uarts:
                uarts[3].write_rx((wire_frame + "\n").encode("ascii"))

        # Behavioral host-side UI/telemetry shortcut (keeps Web Studio interactive prior to STM32 co-sim)
        cmd_action: Optional[str] = None
        if btn == "MENU":
            self.menu_page_idx = (self.menu_page_idx + 1) % len(self.MENU_PAGES)
            cmd_action = f"PAGE:{self.active_page}"
        elif btn == "BACK":
            self.menu_page_idx = 0
            cmd_action = "PAGE:MAIN"
        elif btn in ("ROTARY_CW", "ROTARY_CCW"):
            delta = 1 if btn == "ROTARY_CW" else -1
            page = self.active_page
            if page in ("MAIN", "ISO"):
                cur_iso = int(self.telemetry["iso"])
                idx = min(
                    range(len(self.ISO_STEPS)),
                    key=lambda i: abs(self.ISO_STEPS[i] - cur_iso),
                )
                new_idx = max(0, min(len(self.ISO_STEPS) - 1, idx + delta))
                self.telemetry["iso"] = self.ISO_STEPS[new_idx]
                cmd_action = f"ISO:{self.telemetry['iso']}"
                if self._camera is not None and getattr(self._camera, "rcp", None) is not None:
                    self._camera.rcp.state["iso"] = str(self.telemetry["iso"])
            elif page == "KELVIN":
                self.telemetry["kelvin"] = max(
                    1700, min(10000, int(self.telemetry["kelvin"]) + delta * 100)
                )
                cmd_action = f"COLTEMP:{self.telemetry['kelvin']}"
                if self._camera is not None and getattr(self._camera, "rcp", None) is not None:
                    self._camera.rcp.state["color_temperature"] = str(self.telemetry["kelvin"])
        elif btn == "ENTER":
            cmd_action = f"CONFIRM:{self.active_page}"
        else:
            cmd_action = f"KEY:{btn}"

        self._emit_flatui_refresh()
        return {
            "button": btn,
            "keycode": keycode,
            "active_page": self.active_page,
            "cmd": cmd_action,
            "sidehd_frame": wire_frame,
        }

    def sync_from_camera(self, cam) -> None:
        """Behavioral host-side telemetry pull from ``cam.rcp.state`` into USART2 FlatUI panel."""
        rcp = getattr(cam, "rcp", None)
        state = getattr(rcp, "state", None) if rcp is not None else None
        if isinstance(state, dict):
            if "frame_rate" in state:
                self.telemetry["fps"] = state["frame_rate"]
            if "iso" in state:
                self.telemetry["iso"] = int(state["iso"])
            if "color_temperature" in state:
                self.telemetry["kelvin"] = int(state["color_temperature"])
            if "record_state" in state:
                self.telemetry["recording"] = str(state["record_state"]) != "0"
        self.flatui.render_status(self.telemetry, self.active_page)

    def render_oled_status(self) -> bytearray:
        """Render camera telemetry via the downstream FlatUI 160x128 RGB OLED controller."""
        return self.flatui.render_status(self.telemetry, self.active_page)

    def render_oled_png_bytes(self) -> bytes:
        """Encode the downstream FlatUI 160x128 RGB OLED framebuffer as PNG bytes."""
        return self.flatui.render_oled_png_bytes()

    def get_status(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "arch": self.mcu_arch,
            "state": self.state,
            "connected": self.connected,
            "cycles": self.cycles,
            "flash_size": self.FLASH_SIZE,
            "sram_size": self.SRAM_SIZE,
            "app_flash_base": f"0x{self.APP_FLASH_BASE:08X}",
            "initial_sp": f"0x{self.INITIAL_SP:08X}",
            "protocol": f"#$SIDEHD ASCII ({self.UART_BAUD} 8N1)",
            "peripherals": ["USART1", "USART2", "GPIOA"],
            "active_page": self.active_page,
            "oled_resolution": f"{self.flatui.OLED_WIDTH}x{self.flatui.OLED_HEIGHT}",
            "oled_controller": f"FlatUI {self.flatui.PANEL_CONTROLLER} (via USART2)",
            "oled_lit_pixels": self.flatui.lit_pixels(),
            "gpioa_idr": self.gpioa_idr,
            "button_count": len(self.button_history),
            "last_cmd": self.usart1_tx[-1] if self.usart1_tx else None,
            "last_sidehd_frame": self.last_sidehd_frame,
            "usart2_count": len(self.usart2_tx),
            "rx_count": len(self.usart1_rx),
            "telemetry": dict(self.telemetry),
        }
