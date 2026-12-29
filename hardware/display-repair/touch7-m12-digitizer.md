# Touch 7.0: fitting an EDT EP0700M12 digitizer

The stock Touch 7.0 digitizer (EDT `EP0700MU9`, flex `40-90127-0`) is hard to
find. The EDT `EP0700M12` (flex `40-90188-3 EDT REV.A`) fits and works, with one
difference: **its touch chip answers at I2C address `0x38`, and the camera polls
`0x3e`.** This page records what was measured, the pinout, and how to set the
replacement panel to `0x3e` so it works in the monitor.

> **Scope.** Independent repair notes for equipment you own, shared so owners and
> repair shops can keep out-of-warranty hardware working. Not affiliated with or
> endorsed by RED Digital Cinema; product names are used only to identify the
> hardware. The fix changes one settings byte in the replacement
> digitizer's own chip; nothing in the camera or its firmware is modified, and no
> RED or vendor files are included. You do this work at your
> own risk.

Evidence labels: **[bench]** measured on the author's own camera and monitor
(firmware 7.4.1, top port). **[doc]** from a published vendor document. **[untested]** designed or inferred, not yet tried.

## What was measured

- **The ribbon needs no remapping.** With the M12 tail plugged straight into the
  monitor's touch connector, the chip answers on the camera's bus. **[bench]**
- **It answers at `0x38`.** `read i2c 2 0x38 0x00 8` returns a live touch frame;
  the third byte is the finger count. **[bench]**
- **The camera polls `0x3e`.** `test i2c lcd7` shows the touch line at
  `Addr 3e`. **[bench]**
- **With the addresses matched, touch works fully.** Frame format, coordinates,
  interrupt and reset wiring are all compatible. **[bench]**
- **The M12's controller is not a FocalTech part.** It is a Hycon `HY4614B`
  running EDT firmware that returns FT5x06 / M09-compatible frames. **[bench]**
  (chip marking, register contents) **[doc]**
- **There is no address-select pin** on the Hycon chip (datasheet
  `DS-HY461x` V3.0), and none in EDT's documents. **[doc]**
- **The address is one byte in the chip's settings**, and it can be rewritten
  through the chip's bootloader. After the change the panel works on the camera
  from power-on. **[bench]**

## Touch tail pinout (10-way, 0.5 mm pitch)

| Pin | Signal |
|---|---|
| 1 | GND |
| 2 | 3.3 V |
| 3 | SCL |
| 4 | not connected on the M12 flex |
| 5 | SDA |
| 6 | not connected |
| 7 | /RST |
| 8 | not connected |
| 9 | /INT |
| 10 | GND |

- Pins 1, 2, 10 and the fact that 4, 6, 8 are unconnected were traced on the
  flex. SCL on pin 3 and SDA on pin 5 were confirmed by continuity to the parts
  on the flex. **[bench]**
- The names for pins 7 and 9 come from the common 10-pin layout other panel
  makers publish for this tail, not from an EDT document. Both lines work: reset
  is used by the procedure below, and touch on the camera needs the interrupt.
  **[bench]**
- Measure pin 2 against pin 1 before connecting anything. The Hycon chip's
  supply range is 2.8–3.6 V. **[doc]**
- On any breakout board, find pin 1 with a meter. Ribbon type and board
  orientation can reverse the printed numbers, which would put 3.3 V on /INT.

![A touch tail in a 0.5 mm FFC breakout with jumper leads](touch-tail-breakout.jpg)

*A touch tail in a latching 0.5 mm FFC breakout, with jumper leads to the rig.
The flex shown is the original EP0700MU9 (`40-90127-0`) during its read-out; the
M12 tail goes in the same way.*

## Setting the panel's address to `0x3e`

Done once, on one EP0700M12, and proven on a camera: touch works from power-on
with nothing typed into the camera. **[bench]**

### Where the address lives

![Hycon HY4614B flash map and the address byte](hy46-flash-map.svg)

The address is byte `+0x15` of the chip's 256-byte software settings block, stored
shifted left one bit: `70` = `0x38`, `7C` = `0x3e`.

| Used by | Location of the byte |
|---|---|
| Flash address | `0x9FE15` |
| Read (`FF 03`) and checksum (`FF 62`) commands | `0xFE15` |
| Write packets (`BF`) | `0xEE15` (read offset − `0x1000`) |

Changing `70` to `7C` only sets bits, so it needs write-enable and two write
packets and **no erase**. The chip's firmware runs normally afterwards; no settings
checksum objects. After the change the chip's bootloader also answers at `0x3e`.

### What you need

- The EP0700M12 panel.
- A Waveshare **RP2040-Zero** running MicroPython. Use the Waveshare RP2040-Zero
  build, not the generic Pico build: with the generic build the board did not
  start from a plain power-on. **[bench]**
- A latching 10-way 0.5 mm FFC breakout, five jumper wires, two 4.7 kΩ resistors.
- A computer with Python 3 and `mpremote` (`pip install mpremote`).
- The scripts in this folder: [hy46_rig_selftest.py](hy46_rig_selftest.py) and
  [hy46_addr_write.py](hy46_addr_write.py).
  [hy46_probe_readonly.py](hy46_probe_readonly.py) is an optional read-only dump
  of the two settings blocks.

### Wiring

![RP2040-Zero to touch tail wiring](hy46-reprogram-wiring.svg)

| RP2040-Zero | Tail pin | Signal |
|---|---|---|
| `GND` | 1 and 10 | ground |
| `3V3` | 2 | 3.3 V. Never the 5 V pin |
| `GP5` | 3 | SCL, with 4.7 kΩ to 3V3 |
| `GP4` | 5 | SDA, with 4.7 kΩ to 3V3 |
| `GP6` | 7 | /RST |
| not connected | 9 | /INT, left open |

- Wire with USB unplugged and the tail unplugged from the monitor.
- **Give every signal its own breadboard row.** With SDA, SCL and /RST pushed into
  one row they are one electrical node and the chip is silent on every test. That
  mistake cost a day here.
- Use one set of pull-ups only.

### Steps

1. **Check the rig.** Every line of the short test must say `isolated` and the
   scan must show `0x38`:
   ```
   python3 -m mpremote connect <port> run hy46_rig_selftest.py
   ```
2. **Read-only check.** Enters the bootloader, reads both settings blocks and
   prints the current address byte. Nothing is written:
   ```
   python3 hy46_addr_write.py --check
   ```
3. **Back up the whole chip** (61,184 bytes, about 5 minutes). The file is saved
   only if its sum equals the chip's own checksum. Keep it:
   ```
   python3 hy46_addr_write.py --backup my_panel.bin
   ```
4. **Dry run.** Prints the exact bytes that would be sent. The first line must
   read `0x38 -> 0x3e  (byte 0xFE15: 70 -> 7c)`:
   ```
   python3 hy46_addr_write.py --backup-file my_panel.bin
   ```
5. **Write.** The tool refuses without the backup file and the typed word
   `WRITE`:
   ```
   python3 hy46_addr_write.py --arm --to 0x3e --backup-file my_panel.bin
   ```
6. **Power the rig off and on, scan again**, then refit the panel and test touch
   by finger on the camera.

The tool carries no panel data of its own: your backup file is its reference
for the dry run, the write and the verify.

What the write does, and what to expect:

| Step | Bytes sent | Expected |
|---|---|---|
| Enter bootloader | /RST low 10 ms, high, wait 45 ms, `FF 90`, read 2 | bootloader version (`10 0f` here) |
| Re-read settings | `FF 03 …` | equal to the backup |
| Write enable | `FF 63 03 3D 00 00`, read 1 | `3d` |
| Write settings block | `BF EE 00 00 80` + 128 bytes, `BF EE 80 00 80` + 128 bytes | 60 ms wait after each |
| Read back both blocks | `FF 03 …` | only byte `+0x15` changed |
| Whole-image checksum | `FF 62 10 00 EF 00`, read 1 | old sum + `0x0C` (here `43` → `4f`) |
| Reset and scan | | chip at `0x3e`, nothing at `0x38` |

Checks made after the write here: the chip answered at `0x3e` after each of five
resets and after a full power-off; its registers and name string were unchanged;
on the camera `test i2c lcd7` passed the touch line at `3e` and touch worked from
power-on. **[bench]**

### Cautions

- **Never send `FF 91`.** It erases the whole application area, and restoring it
  has not been tried. None of the scripts here send it.
- 3.3 V only. Run the bus at 100 kHz or below (the scripts use 50 kHz).
- Do not disturb the rig between write-enable and the read-back.
- To go back: `--arm --to 0x38 --backup-file my_panel.bin`. The reverse
  direction has not been exercised. **[untested]**
- Done on one panel (bootloader version `10 0f`) and tested on one camera. Other
  panel batches are untested.

## Registers read from the M12 in normal mode **[bench]**

Read through the camera shell (`read i2c 2 0x38 <reg> <len>`, length 1–8).

| Register | Value | Meaning per Hycon application note |
|---|---|---|
| `0x80` | `0f` | Touch threshold |
| `0x88` | `64` | Report rate, 100 Hz |
| `0x94` / `0x95` | `1c` / `10` | Sensor channels in use (28 × 16) |
| `0xA6` | `05` | Project firmware version |
| `0xA7` | `2d` | Library version |
| `0xA8` | `70` | "TP information". Not the address: it reads `70` on the original too, and still reads `70` after the address change |
| `0xA9` | `15` | Chip ID |
| `0xB0` | `0f` | Bootloader version, low byte |
| `0xBB`… | `EP0700M12*A0G_151020$` | Project name string |

The chip's settings blocks are not visible through these registers.

For comparison, the original EP0700MU9 was read on the same rig (read-only). It
answers at `0x3e`, has the same 28 × 16 sensor grid, and identifies as a FocalTech
FT5x06-family chip (register `0xA3` = `55`). The two panels use unrelated chips
that present the same register layout to the camera. **[bench]**

## Hycon HY46xx bootloader notes

Collected from Hycon's application notes and Hycon's own Linux/Android driver
samples, and confirmed on this chip where marked. Useful to anyone working with
these panels. **[doc]** unless marked.

**Flash map**

| Region | Flash address | Size | Offset in an update file |
|---|---|---|---|
| Bootloader (never rewritten by an update) | `0x90000`–`0x90FFF` | 4 KB | – |
| Application | `0x91000`–`0x9FCFF` | 59 KB | `0x0000` |
| Hardware settings | `0x9FD00`–`0x9FDFF` | 256 B | `0xED00` |
| Software settings | `0x9FE00`–`0x9FEFF` | 256 B | `0xEE00` |

**Entering the bootloader:** pulse reset low for more than 5 ms, then send the
first command 20–70 ms after reset goes high. Normal register access is
available about 1 s after reset. This is why the work needs its own rig: it takes
control of /RST and writes longer than the camera's shell allows.

**Commands** (I2C writes to the chip's address; maximum clock 200 kHz, and
several users report these chips only behave at 100 kHz or below):

| Bytes | Action |
|---|---|
| `FF 90`, then read 2 | Bootloader version |
| `FF 03 addrH addrL len`, then read `len` | Read flash; address is the file offset plus `0x1000` **[bench]** |
| `FF 62 10 00 EF 00`, wait 200 ms, read 1 | 8-bit sum of the whole image (start `0x1000`, length `0xEF00`) **[bench]** |
| `FF 63 03 3D 00 00`, then read 1 | Write enable; `3D` back means enabled **[bench]** |
| `BF addrH addrL 00 80` + 128 data bytes | Write one block; address is the file offset **[bench]** |
| `FF 91` | Erase the application area (wait 1.5 s). Not used here |

- The read and checksum commands are used by Hycon's own driver before any
  write-enable, so they are read-only operations.
- The application note describes a settings-only update: write-enable, then
  write the settings blocks, with no erase.

**Where the documents are**

- Application notes: `HY461x_Application Notes` V2.2 (English) and
  `HY46XX_Application-Notes` V4.0 (Chinese). Both state the slave address "can be
  set to any value", default `0x38`; neither says where it is stored.
- Datasheet: `DS-HY461x` V3.0.
- Driver samples: Hycon's `Linux_driver_sample_code.zip` and the Hycon driver
  packages on Higgstec's download page; mainline Linux `hycon-hy46xx.c`.

## Untested idea: an address translator inside the monitor

**Not built and not tested.** This is a paper design, recorded for anyone who
would rather not write to the panel's chip. It is not a proven repair; the
proven route is the address change above.

An LTC4316 in the SCL/SDA lines XORs the address byte. `0x3e` XOR `0x38` =
`0x06`, so the translation value is `0x06`. Camera side on SCLIN/SDAIN, digitizer
on SCLOUT/SDAOUT. Power it from tail pin 2 (the chip runs from 2.25–5.5 V). Pins
1, 7, 9 and 10 go straight across. Designed and checked on paper; not built.

The Adafruit LTC4316 breakout (product 5914) can be used with two changes,
checked against its published schematic and board files:

| Change | Why |
|---|---|
| Fit a 147 kΩ 1 % resistor in the empty through-hole position `R7` (XORL to VIN) | With the on-board 100 kΩ to ground this gives XORL/VCC = 0.405, inside the 0.391–0.421 window for lower bits `0110` |
| Solder-bridge `R4` (86.6 kΩ, the middle of the three resistors beside the chip) | Ties XORH to ground: upper bits `000`. The two DIP switches then have no effect |

- Header order on that board: VIN, GND, SCL in, SDA in, SCL out, SDA out, READY,
  ENABLE. Leave READY and ENABLE open (ENABLE has an on-board pull-up).
- The board has no regulator and pulls all four bus lines to VIN through 10 kΩ,
  so both sides sit at the monitor's 3.3 V.
- Meter check before connecting the digitizer: with 3.3 V applied, the XORL
  node should read 1.29–1.39 V and `R4` should read 0 Ω.
- Expected result from the shell: `read i2c 2 0x3e 0xa6 1` returns `05`, and
  `read i2c 2 0x38 0x00 1` fails.
