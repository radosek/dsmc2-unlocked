# Touch LCD Repair

Spare-part and repair notes for the RED DSMC2 **Touch LCD** monitors. The panel
and connector part numbers here come from owner teardowns of the author's own
hardware; RED does not publish them, so verify them against your own unit before
ordering.

## RED DSMC2 Touch 7.0 (7″)

- **LCD panel: `LD070WU2-SM01`.** This panel can be sourced easily. Confirm the
  video interface matches your driver board before fitting (4-lane MIPI DSI,
  1200×1920).
- **Touch digitizer: `EP0700MU9` by EDT** (flex drawing `40-90127-0`). Hard to
  source. Its controller is a FocalTech FT5x06-family chip at I2C address `0x3e`.
  The LCD and the touch layer are independent, so video is untouched by a
  digitizer swap.

  - **Use `EP0700M12` (flex `40-90188-3`) as the replacement.** Bench result on
    firmware 7.4.1: the M12 tail plugs straight into the monitor board with **no
    pin remapping**, and touch works fully once its I2C address matches.
  - **The one difference is the address.** The M12 answers at `0x38`; the camera
    polls `0x3e`. The M12's chip is a Hycon `HY4614B` that returns
    FT5x06 / M09-compatible frames. It has no address-select pin, but it stores its
    address as one byte of its own settings, and that byte can be rewritten.
  - **The fix: set the replacement panel to `0x3e` before fitting it.** One byte,
    written through the chip's bootloader with an RP2040 board, five wires and two
    resistors. Done and proven: the panel then works on a stock camera from
    power-on, with nothing changed in the camera. Step-by-step, wiring, pinout and
    tools: **[touch7-m12-digitizer.md](touch7-m12-digitizer.md)**.
  - **`EP0700M06` will NOT work**, even though it is easier to source. M06 uses a
    **different protocol** (a `0xF9`/`0xAA 0xAA` framed read with an XOR CRC and
    4-byte write frames) that the camera does not parse, so no harness alone fixes
    it. (Source: the Linux `edt-ft5x06` driver documents the M06-vs-M09/M12 split.)
  - This path also recovers a **stock panel whose touch digitizer is dead**: video
    keeps working regardless; only the digitizer needs replacing.
  - Status: the straight-through pinout, both addresses and the address change are
    **bench-verified** on one panel and one camera. An I2C address translator
    inside the monitor is an alternative that has been designed but not built.
  - Corrections to earlier versions of this page: no pin-out adapter is needed,
    the M12 is not a FocalTech part, and RED does not "strap" an address pin (the
    chip has none).
- **Side-button connector board: `DF40C-10DS-0.4V(51)`** (Hirose DF40 series,
  10-pin, 0.4 mm pitch). This connector is fragile. After reseating, secure it (UV
  resin or hot-glue) so it does not work loose again.

> An earlier parts list recorded the 7″ touch panel as `EP0700M12`. To be precise:
> the **original** fitted panel is `EP0700MU9` (M09-class). `EP0700M12` is **not** the
> original, but it **is** the recommended replacement: it returns the M09/M12-style
> frames the camera expects (see above). `EP0700M06` is the one that is incompatible.

## RED DSMC2 Touch 4.7 (4.7″)

- **LCD panel: the screen from a Xiaomi Redmi 1S** fits and can be sourced for a
  few dollars.
- **Touch digitizer: fused to the original glass.** The touch layer is laminated
  to the display, so a swap means separating them first. A phone-display repair
  shop that does glass/digitizer separation can likely do this.
- The side-button connector on the 4.7″ is **not yet confirmed** (it may or may
  not be the same `DF40C` part as the 7.0″).

## Mounting threads (LCD / EVF)

- Stripped mounting threads take a **thread insert, M4 × 0.7**. Use a branded
  thread-repair (coil) kit.

## Public references

RED's operation guides list the monitor specs (the 4.7″ is 1280×720, part
730-0019) but do not name the panels or driver boards. The notes above are for the
**RED Touch 7.0** and **Touch 4.7**; the later **7″ Ultra-Brite** is a separate
monitor and is not covered here.

- [DSMC2 Displays and EVFs (DRAGON-X guide)](https://docs.red.com/955-0181_v7.4/DSMC2_DRAGONX_7_4/Content/2_Components/10_Displays.htm)
