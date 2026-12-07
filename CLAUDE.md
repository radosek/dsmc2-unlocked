# dsmc2-unlocked — agent guide

Public repo: owner docs, repair, and the **canonical published tooling** for RED DSMC1/DSMC2
cameras ("what's possible"). The DSMC2 app firmware is already fully reverse-engineered — RE
is not a TODO here, don't re-derive it.

> **⛑ AGENT START — before any firmware/bench/shell task, every time:**
> 1. **Use the shipped Rust tooling — never hand-roll a script or guess a shell verb.** A tool
>    already exists for almost everything:
>    - `tools/dsmc-fw-core` — FW decrypt/unpack, `.preset`/`.cfg`/`.overlay`, FPGA bitstream, NAND recovery.
>    - `tools/dsmcdbg` + `tools/dsmc-core` — live camera verify/capture/diff (serial + RCP).
>    - `tools/red-log-decoder` — decode the encrypted RED log (XOR pad).
>    - `tools/rom-recovery` — UART3 ROM-boot unbrick image + NAND serial tools.
>    - `tools/fw-crypto` — the 2 public FW decrypt keys. `tools/dsmc-web` — WASM workbench.
>    - If the `dsmc-tooling` MCP / skill is available, call `dsmc_search` / `dsmc_tools` /
>      `dsmc_howto` FIRST to get the exact invocation and the characterized recipe.
> 2. **The firmware is already decompiled, named and documented — read docs before Ghidra.**
>    - `docs/` — `whats-possible.md`, `models.md`, `platform.md`, `features/`, `firmware/`,
>      `custom-fw/`, `hardware-fw/`, `access/` (serial-shell etc.), `research-notes.md`.
>    - `README.md` — the Ghidra block: symbol/RTTI/subsystem maps, the scripts (`DecFn`,
>      `RefsToRange`, `WhoCalls`, `LabelFromLogStrings`) and the full rebuild recipe.
>    - The labeled Ghidra project itself and the clean/typed reworked source are NOT in this
>      public repo (they live in the private working tree + the private SDK repo). Here, read
>      `docs/` and the symbol maps; rebuild Ghidra from the recipe only to read a new fn.
> 3. **Not just the OMAP app — the peripheral firmwares are documented too.** ISP/IOB
>    (Xtensa), LSB FPGA, mini-mag, STM32 accessory MCUs: `docs/hardware-fw/peripheral-firmware.md`,
>    `docs/hardware-fw/stm32-peripheral-mcus.md`, `docs/hardware-fw/accessory-bus.md`,
>    `docs/platform.md`. Read these before assuming a peripheral is unexplored.
> 4. **TEST WITHOUT THE CAMERA — emulate before bench/flash, never flash to discover.**
>    - **Whole image:** the vbrain full-system emulator `emulator/` (`python3 -m emulator.cli`,
>      see `emulator/README.md`) — real `dsmc_program.mem` + OMAP MMIO + ThreadX; boot /
>      symbol-move / patch-on-boot tests with no hardware.
>    - **Per-function / per-patch:** `tools/dsmc-fw` `test` / `verify` (Unicorn-backed cave
>      validators) validate a change image-independently before any flash.
>    The camera is the final confirmation, not the development loop.

## Safety
Development, not a shipping product. **Nothing here is flash-ready by default.** A pre-shell
change applied wrong can brick a body. Flash only proven changes, only to the inactive slot;
back up calibration + a stock firmware package first. The build/flash tooling is fail-closed
(inactive-slot only, on-camera crc32 match, then BOOT_IMAGE flip) — respect the gates.

## Scope
This is the PUBLIC repo. Two sibling repos exist (see `README.md` for the split): a private
contributor SDK with the buildable/clean/typed source, and the author's private working tree
with raw dumps. DSMC3/Komodo is **not** part of this project and never appears here. Never
commit real hardware serials, raw firmware/RAM dumps, or any signing key.
