# LSB FPGA Repair

Diagnosis and repair notes for the FPGA on the RED DSMC2 **Left Side Board
(LSB)**: how to tell that it has failed to load, how to reach it over JTAG through
the **J7** connector, and how to read and rewrite its configuration flash.

Measured on the author's own hardware with a **rev 5** LSB. RED does not publish
any of this, so verify it against your own board before relying on it. A rev 4
LSB has not been probed.

> **Scope.** Independent repair notes for equipment you own, shared so owners and
> repair shops can keep out-of-warranty hardware working. Not affiliated with or
> endorsed by RED Digital Cinema; product names are used only to identify the
> hardware. It uses only the stock FPGA image from a firmware
> package you already have; no RED image is included here, and nothing in the
> camera's own firmware is changed. You do this work at your
> own risk.

**Contents:** [Background](#background) · [Diagnosis](#diagnosis) ·
[The J7 connector](#the-j7-connector) · [Wiring the JTAG cable](#wiring-the-jtag-cable) ·
[Using JTAG](#using-jtag) · [The flash (U8)](#the-flash-u8) ·
[Reading and writing the flash](#reading-and-writing-the-flash) ·
[A bad data line](#a-bad-data-line-and-the-8-bit-image) ·
[Shell commands that write the flash](#shell-commands-that-write-the-flash) ·
[Status](#status)

## Background

### What the LSB FPGA does

The LSB carries a Xilinx **Kintex-7 XC7K325T** (FFG676 package). It is not a
helper chip; several core camera functions run inside it:

- **Media.** The SATA link to the SSD passes through logic in this FPGA.
- **Picture.** It sits in the video path to the I/O board, and runs the proxy
  encode and the 3D LUT.
- **Monitors.** It detects a monitor being plugged in or removed.
- **Sync.** It holds the frame-sync generator and the genlock input.
- **Its own housekeeping.** A small soft CPU inside the design reads, checks and
  rewrites the FPGA's flash, and reports die temperature and core voltages.

With the FPGA not running, the camera still boots to its menus, but it has no
media, a black live view, and a log full of LSB errors.

### How it starts

The FPGA loads itself at every power-on from a parallel NOR flash (**U8**) on the
same board. The main CPU has only two wires into that process.

```
                      PROG_B (GPIO 138) ──►┌──────────────┐  A[..], D[15:0]  ┌───────────┐
OMAP (main CPU)       DONE   (GPIO 153) ◄──│  Kintex-7    │◄────────────────►│ U8  NOR   │
                      RESET  (GPIO 122) ──►│  XC7K325T    │   Master BPI     │ flash     │
                                           └──────┬───────┘   16-bit         └───────────┘
                                                  │ JTAG, 1.8 V
                                           ┌──────┴───────┐
                                           │ J7 (26-pin)  │── flex + breakout ── JTAG cable ── PC
                                           └──────────────┘
```

- `PROG_B` asks the FPGA to reload from flash. `DONE` goes High when the load has
  worked: about 2.3 s on a healthy board.
- The CPU **cannot push a bitstream** into the FPGA. There is no data path.

### Why JTAG

Every flash command in the debug shell (`test wlsb img …`, `factory_flash`,
`force_factory`, the automatic LSB upgrade) is carried out by the soft CPU
**inside the running design**. If the FPGA never loads, that soft CPU does not
exist and all of those commands time out.

So for a board whose `DONE` stays Low, the only ways in are JTAG through **J7** or
replacing the board. Other GPIOs, I2C, 1-Wire, the power sequencer, the bootloader
and UART ROM boot were all checked; none reach the FPGA's configuration pins.

## Diagnosis

### Symptoms

- Camera boots to the UI, but live view is black and no SSD is seen.
- `test spi lsb` fails: reads return `00000000` and writes do not stick, while
  `test spi iob` and `test spi isp` pass.
- The decoded log repeats `SPI ACK not received`, `fpga_read(6,...) failed`, IOB
  `PCS ... Fault` lines and a SATA FPGA timeout.
- `test wlsb ver` reports `Upgrade HW: 0   SW: 0`.

### Confirm it from the shell

The shell is reached as described in
[docs/access/serial-shell.md](../../docs/access/serial-shell.md).

```
test gpio read 153          # DONE.  Healthy: "Port Pin 153 is High"
set debug log_to_shell 1    # test wlsb prints to the log, not the shell, without this
test wlsb ver
test wlsb oc                # FPGA die temperature and core rails, from the design
set debug log_to_shell 0    # turn it back off: a dead FPGA floods the port
```

| Reading | Healthy LSB | FPGA not loaded |
|---|---|---|
| `test gpio read 153` | High | **Low** |
| `test wlsb ver` | `HW: 5  SW: 192` (rev 5 board, firmware 7.4.1) | `HW: 0  SW: 0` |
| FPGA die temperature | about 60 °C with heatsink | about 40–48 °C, close to board temperature |

`DONE` Low is the whole diagnosis at this stage. `test wlsb prog` pulses `PROG_B`
to ask for a reload.

> Reading GPIO 138 (`PROG_B`) back tells you nothing: that pad's input buffer is
> off. GPIO 139 is a lens-mount line, not `INIT_B`, despite sitting next to 138.

### Rule out power with a meter

Expected readings on a powered rev 5 board:

| Rail | Where | Reading |
|---|---|---|
| VCCINT (core) | tantalums C109 / C110 / C111 | about 1.0 V |
| VCCAUX and config bank (1.8 V) | U14 output | about 1.8 V |
| LSB input | J10, the 10-pin power connector | 14 V and 5 V |

If the core or 1.8 V rail is missing, fix that first; JTAG will not help.

## The J7 connector

**J7** is a service connector on the back of the LSB, with nothing plugged into
it, next to U7 (TPS2590 power switch) and U1 (DS2431 1-Wire ID EEPROM).

![J7 on the back of the LSB, beside U7 and U1](j7-location.jpg)

*Back of a rev 5 LSB. J7 is at the left edge, with its corner pins (1, 2, 25, 26)
marked on the silkscreen. J2 (top) is a different, 14-pin connector and is not
JTAG.*

- **On the board: Molex SlimStack `502426-2630`** (26 circuits, 2 × 13, 0.4 mm pitch).
- **Mating plug: Molex `502430-2610`.**
- **Do not probe J7 with meter tips or clips while powered.** At 0.4 mm pitch a
  probe bridges two pins and can short a 3.3 V pin to a 1.8 V one. Build a
  breakout instead.

### The breakout

![The J7 flex breakout, wired to a perfboard that carries the series resistors](j7-flex-breakout.jpg)

*The breakout used here: a flex with the Molex plug at one end and 26 numbered
solder pads at the other. Six pads are wired to a perfboard carrying the four
series resistors and a header for the JTAG cable.*

- Straight 1:1 flex, about 120 mm long, stiffener under the plug.
- The LSB has to stay seated and powered in the camera while you use it; the tail
  exits on the odd-pin side.
- The Molex land pattern is the only part that must be exact; use Molex's own
  footprint.

### Pinout

Two columns of 13: odd pins in one column (1…25), even pins in the other (2…26).

| J7 pin | Measured | Function |
|---|---|---|
| 1, 15, 16, 21, 22 | 0 V, continuity to ground | **GND** |
| **11** | 1.75 V | **TCK** |
| **13** | 1.75 V | **TMS** |
| **17** | 1.75 V | **TDI** |
| **19** | 1.75 V | **TDO** |
| **20** | 1.75 V, 0 Ω to the U14 1.8 V rail | **VREF** |
| 4, 7, 14 | 3.2 V | 3.3 V domain. **Never connect.** |
| 18 | 0 V, but not ground | unknown; leave open |
| 2, 3, 5, 6, 8, 9, 10, 12, 23–26 | not measured | unknown; leave open |

The voltages and the VREF continuity are meter readings. The TCK/TMS/TDI/TDO order
was found by trial and is confirmed: with this order the chain scan returned the
Kintex IDCODE and a full configuration load succeeded.

## Wiring the JTAG cable

![J7 to JTAG cable wiring](j7-jtag-wiring.svg)

| Cable lead | In series | J7 pin |
|---|---|---|
| GND | nothing | 1 (any ground pin will do; add a second, such as 16 or 22) |
| VREF | nothing | **20 only** |
| TCK | 330 Ω | 11 |
| TMS | 330 Ω | 13 |
| TDI | 330 Ω | 17 |
| TDO | 330 Ω | 19 |

- **The JTAG bank is 1.8 V.** Use a cable that takes its drive level from VREF
  (Xilinx Platform Cable USB II, Digilent JTAG-HS2/HS3). A bare 3.3 V FTDI breakout
  with no level shifting will overdrive the bank.
- **VREF goes to pin 20 and nowhere else.** Pins 4, 7 and 14 carry 3.3 V; VREF on
  one of those makes the cable drive 3.3 V into the 1.8 V pins.
- **One 330 Ω resistor in series with each signal lead.** They limit the current
  to about 5 mA if a lead is ever on the wrong pin, and the link works fine with
  them left in. No pull-ups or pull-downs. Leave the cable's other leads (INIT,
  PROG, DONE, CCLK, DIN) unconnected.
- **Meter-check before powering:** VREF lead to pin 20 about 0 Ω, each signal lead
  about 330 Ω, no continuity between neighbouring pads.
- **Order:** wire with all camera power removed and the cable's USB unplugged.
  Power the camera first, then plug in the cable. On the Platform Cable the status
  LED turns green when it senses VREF; amber means stop and re-check.

## Using JTAG

What was used: Platform Cable USB II, ISE 14.7 iMPACT on a Windows 7 PC, TCK at
the slowest speed (**750 kHz**). iMPACT puts the speed back to 6 MHz whenever it
reconnects; the speed in use is shown at the bottom right of its window. Vivado or
openFPGALoader should do the same job but were not tried here.

### 1. Scan the chain

Scan first and load nothing. Expected: one device, `xc7k325t`, IDCODE
**`0x03651093`** (the top digit is the silicon revision and may differ).

- **IDCODE found:** the FPGA is alive. The fault is the flash, the flash contents
  or the connections between flash and FPGA.
- **Nothing found:** re-check wiring and VREF. If it is right, the FPGA or its
  power is the fault and the realistic fix is a board swap.

### 2. Read the status register

Before loading anything, read the device status (iMPACT: Debug → Read Device
Status) and save the text. It records why the last flash boot failed, and a load
overwrites it. It also prints die temperature, VCCINT and VCCAUX. The mode pins
read `010` (Master BPI: load from parallel flash, 16-bit).

| Status | Points at |
|---|---|
| Wrap error, no CRC error | the sync word is never seen: blank flash, or a broken address/data line |
| CRC error | an image is found but damaged, for example an interrupted upgrade |
| ID error | the image is for a different device |

### 3. Load the bitstream into the FPGA's RAM

This is a test, not a repair. It writes only the FPGA's volatile configuration, is
gone at power-off, and cannot make the flash worse.

1. Get `lsbfpga/wlsbfpga.5.bin` for **your board revision** from an unpacked
   firmware package ([docs/firmware/extraction.md](../../docs/firmware/extraction.md)).
   `.5.` is rev 5, `.4.` is rev 4. **Never load the other revision's image**: the
   two differ in most of the configuration data, which means different pin use.
2. Unpack it with the repo tool:
   ```
   dsmc-fw-core fpga unpack wlsbfpga.5.bin --out wlsbfpga.5.bit
   ```
   The tool names its output `.bit`, but it is the raw stream with no `.bit`
   header yet. It should report sync at byte 48 and IDCODE `0x03651093`. For firmware 7.4.1
   rev 5 the output is 11,534,336 bytes, sha256 `7fc2b50e…a0bf7c02`.
3. The tool's output is the raw configuration stream. iMPACT wants a `.bit` header
   in front of it; [`bin2bit.py`](bin2bit.py) adds one:
   ```
   python3 bin2bit.py wlsbfpga.5.bit wlsbfpga5_impact.bit
   ```
4. **Put a fan on the FPGA** if its heatsink is off. See the heat note below.
5. In iMPACT: assign the file to the device, answer **No** to attaching an SPI/BPI
   PROM, leave Verify unticked, then Program. At 750 kHz the load took **247 s**.
   iMPACT reports that it changed the startup clock to `JtagClk` in memory; that is
   expected and needed, because the image is built to start from the flash clock.
6. Keep the camera powered and go back to the shell.

> **Heat.** An unconfigured FPGA idles around 47 °C. Once configured with its
> heatsink off it reached **81–86 °C within a few minutes**; the part's limit is
> 85 °C. Watch `test wlsb oc` and cut power if it climbs. Do not run a loaded
> design on a bare die without airflow.

### 4. Let the loaded design inspect the flash

With the design running, its soft CPU can read U8 for you:

```
test gpio read 153            # now High
test wlsb ver                 # FPGA SVN: 60417 (same as the healthy camera)
test wlsb img                 # healthy: "Current image is: Upgrade"
test wlsb img check upg       # read-only CRC check of the upgrade image
test wlsb img check fac       # read-only CRC check of the factory image
```

`test spi lsb` keeps failing after a RAM-load and `ver` keeps showing
`HW: 0 SW: 0`: the application caches what it found at boot. The RAM-load is for
diagnosis, not for using the camera.

Healthy reference (rev 4 board, firmware 7.4.1). The bracket is
`[hardware revision : image version]`:

```
Upgrade Image [4:192] CRC PASSED 27475E73(exp) == 27475E73(act)
27-Apr-2020 13:12:39 PDT
```

| `img check` result | Points at | What to do |
|---|---|---|
| Both pass, but the board will not boot from flash | the jump stub or the boot path | read the flash out before writing anything |
| Upgrade fails, factory passes, revision and version numbers look right | a corrupt upgrade image, for example an interrupted update | rewrite the upgrade slot (see [Shell commands that write the flash](#shell-commands-that-write-the-flash)) |
| Both fail and the revision, version or date text look wrong in a regular way (same bit set in every number, letters changing case) | a flash data line not making contact, not bad data | **do not write the flash** from the shell; see [A bad data line](#a-bad-data-line-and-the-8-bit-image) |

## The flash (U8)

![U8 flash layout](u8-flash-map.svg)

| Flash offset | Contents |
|---|---|
| `0x000000` | block 0, blank except for its last four bytes |
| `0x01FFFC` | **jump stub**, to `0x02004F`. A few standard configuration commands that tell the FPGA to restart from the upgrade slot. Its first words are what the design reports as the selected image, and what `img set` rewrites |
| `0x020050` | **factory** image (slot `0x020000`, `0xB00000` bytes). Written at manufacture; no firmware package contains it |
| `0xB20000` | **upgrade** image, `0xB00000` bytes. The one firmware updates rewrite, and the one a healthy board runs |

- **Boot order.** The FPGA reads from address 0, meets the jump stub and restarts
  from the upgrade image. If that image does not load it falls back to the factory
  image.
- **Back up before erasing.** On the rev 5 board read here the factory image was
  an older build (`[5:190]`, 2018) than the upgrade image (`[5:192]`, 2020), so it
  cannot be recreated from a firmware package. Read the whole chip to a file
  first.
- Correction to an earlier version of this page: block 0 is not a separate "boot
  selector", and there is a fallback.

### Which chip is U8

| Board | Top marking | Part | Command set |
|---|---|---|---|
| Rev 5 | `8ZA15 / RB163` | Micron **MT28EW256ABA1HPC**, 256 Mbit, 64-ball BGA, 128 KB blocks | AMD/JEDEC style (unlock cycles `AA` / `55`) |
| Rev 4 | `512P30TF` | Micron/Numonyx **P30**, 512 Mbit | Intel style (`60`/`D0` unlock, `20`/`D0` erase, `FF` read array) |

The rev 5 part was confirmed by Micron's marking decoder and by reading its ID over
JTAG (manufacturer `89`, device code `19`). The rev 4 part is from one board
photo. Because the part changed between revisions, `test wlsb force_factory`,
which sends Intel-style commands, probably does nothing on a rev 5 board (not
tested).

## Reading and writing the flash

All of this was done on one rev 5 board. Only one program can hold the cable:
close iMPACT before running `xtclsh`, and the reverse.

### With iMPACT 14.7

iMPACT reads, erases and programs the flash through a small helper design it loads
into the FPGA.

| Setting | Value |
|---|---|
| Part entry | `SPANSION S29GL256P`, BPI PROM, Data Width 16, RS pins Not Used. iMPACT has no MT28EW entry; this one works |
| Bank voltage | "Configuration Bank Voltage: 1.8V or lower", in both the erase and the programming properties |
| Readback | FLASH menu. Always reads the whole 32 MB chip: a 94 MB `.mcs` text file, 753 s at 750 kHz, 351 s at 6 MHz |
| Byte order | the `.mcs` byte order is the camera's byte order |
| Timings | full chip erase 51 s; blank check 218 s; program and verify one image 1,012 s at 6 MHz |
| "A CFI file is not detected" | informational; erase, program and verify work without one |

Take the readback twice and compare the files. A fast readback goes through all 16
data lines at speed, so on a board with a marginal data line the two files differ
on that bit. That difference is the diagnosis.

### Pin by pin: the boundary-scan reader

[`bscan_flash_read.tcl`](bscan_flash_read.tcl) reads the flash with **no design in
the FPGA at all**. It puts the FPGA in EXTEST, drives the flash address and control
pins directly and captures the data pins, one flash word per scan. In the
read modes listed below flash write-enable is held High, so nothing can be
written. It is slow, but it sees each pin separately.

Run it from the "ISE Design Suite 32 Bit Command Prompt" (it uses the ChipScope
`CseJtag` Tcl interface that ships with ISE 14.7; cable port `USB21` unless
`BSCAN_PORT` is set):

```
xtclsh bscan_flash_read.tcl id                                  # IDCODE, DONE status, pin sample
xtclsh bscan_flash_read.tcl read <start_word> <count> <file>    # one scan per word
xtclsh bscan_flash_read.tcl dread <start_word> <count> <file>   # hold each address for several scans
xtclsh bscan_flash_read.tcl locks                               # block-lock status, read-only
xtclsh bscan_flash_read.tcl temp                                # FPGA die temperature
```

- Addresses are 16-bit word addresses in hex (byte address ÷ 2).
- One scan takes 6.7 ms at 750 kHz and 2.4 ms at 12 MHz; a whole image slot
  (5.77 million words) took about 4 hours.
- The cell numbers in the script are for the XC7K325T in the FFG676 package on a
  rev 5 LSB only.
- The MT28EW has per-block write locks. `locks` reports them; on the board read
  here nothing was locked or protected.

## A bad data line and the 8-bit image

### The fault

The board this page was written around would not load from flash (`DONE` Low, wrap
error), although the FPGA, the rails and the flash contents were all good. The
fault was one flash data line, **D13** (FPGA ball E22):

- Four whole-chip iMPACT readbacks agreed on every bit except bit 13, which was
  wrong in about 20 % of words.
- By boundary scan, bit 13 arrived exactly **one scan late**: a read of word *n*
  returned the true bit 13 of word *n* − 1. The other 15 bits were right on every
  word.
- So the flash data is intact and the line conducts only marginally, most likely a
  cracked solder joint under one of the two BGAs. The joint itself is unrepaired.

### The workaround

A reflow of U8 or the FPGA is the hardware repair. What was done instead uses a
standard Kintex-7 feature: the FPGA can also load from a parallel flash **8 bits at
a time**, taking one configuration byte from `D[7:0]` of each flash word and
ignoring `D[15:8]`.

![16-bit and 8-bit flash layouts](x8-boot-layout.svg)

How the 8-bit image is built from the stock rev 5 configuration stream (the
unpacked `wlsbfpga.5.bit`):

1. Blank the last `0x400` bytes of the stream (the version label; it is not
   configuration data).
2. For each byte of the stream, write one 16-bit flash word: low byte = that byte
   with its bits reversed, high byte = `FF`.
3. Place the result at flash byte address `0x020000`. It ends at `0x161FFFF`.
   Leave block 0 blank: no jump stub, no second copy.

The image written here also had its configuration clock raised from 3 MHz to
6 MHz (one header field, with the stream's CRCs recomputed), because an 8-bit load
needs twice as many clock cycles. That 6 MHz form is the one that was proven.

Sequence used: a full readback kept as the backup, a `locks` check with the script,
then in iMPACT full chip erase, blank check, program and verify, and a readback
compared with the file. The board then loaded from flash at a cold power-on, and
in the camera `test spi lsb` passes and the log is clean.

### Living with the 8-bit image

The layout carries no version label, so the design reports odd values. All of
this is expected:

| Command | Stock layout | 8-bit layout |
|---|---|---|
| `test wlsb ver` | `HW 5, SW 192` | `HW 65410, SW 65280` |
| `test wlsb img` | "Current image is: Upgrade" | "Current image is: Factory" |
| `test wlsb img check fac` / `upg` | pass | `CRC FAILED`, with a blank expected value |

> **Never let the camera write the LSB flash on such a board.** The LSB FPGA
> upgrade, `test wlsb factory_flash`, `img set` and `force_factory` would each
> overwrite part of the image, and there is no fallback copy. Only firmware 7.4.1
> has been run on such a board. If the flash is ever damaged, rewrite it over
> JTAG.

## Shell commands that write the flash

These rewrite U8 through the soft CPU in the running design, so they only work
once the FPGA is loaded (from flash, or by a RAM-load). Read both `img check`
results first, and do not run any of them on a board with a suspected data-line
fault: writes use the same lines.

| Command | What it does |
|---|---|
| `test wlsb force_factory` | sends an erase for flash block 0, then pulses `PROG_B` |
| `test wlsb factory_flash fac\|upg <file>` | erases and rewrites a whole image slot from a file on the recording media |
| `test wlsb img set …` | rewrites the first words of the jump stub |
| LSB FPGA upgrade during a firmware update | erases and rewrites the upgrade slot; runs when the FPGA's version differs from the package |

They are the right tools for an FPGA with a **corrupt upgrade image**
(`img check upg` fails, `img check fac` passes, data lines good). If the board
still boots from its factory image, the running design can rewrite its own
flash and no JTAG is needed. If it does not boot at all, RAM-load the design
over JTAG first, then use these commands. That second sequence has not been run
here.

## If the board cannot be saved

Fit another LSB of the same revision. DSMC2 pairs the LSB to the body by serial: a
swapped board boots, then shuts down about 30 s later with `Error 0x03`
(`LSB board info does not match`). Matching a replacement board to the body is a
service operation and is outside this guide.

## Status

| Item | Status |
|---|---|
| J7 connector part numbers, pinout, 1.8 V level, signal order | confirmed on a rev 5 LSB |
| OMAP has only `PROG_B` / `DONE` / reset to the FPGA | confirmed on hardware |
| RAM-load of the stock rev 5 image through iMPACT | done once, successful |
| U8 part on rev 5 (MT28EW256ABA) | confirmed by marking and JTAG ID read |
| Flash layout, jump stub and fallback | read out of one rev 5 board |
| Whole-chip readback, erase, program and verify with iMPACT | done on one rev 5 board |
| Boundary-scan read of the flash | done; a whole slot read and checked against its own checksums |
| 8-bit image for a bad upper data line | written, verified and cold-booted on one rev 5 board |
| Rev 4 LSB: J7 pinout, flash layout | not checked |
| Vivado / openFPGALoader | not tried |
| Rewriting U8 from a RAM-loaded design; `force_factory` on rev 5 | not tried |
| Writing 16-bit data back through the faulty line | not tried |

## Public references

- Xilinx UG470, *7 Series FPGAs Configuration User Guide*: Master BPI mode, bus
  width auto-detection, 8-bit and 16-bit loads, warm-boot restart, the `BOOTSTS`
  and `STAT` registers.
- Xilinx DS182, *Kintex-7 FPGAs Data Sheet*: configuration bank voltages.
- Micron MT28EW datasheet: command set and block protection.
