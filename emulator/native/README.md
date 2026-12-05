# Native accelerator binaries (optional)

`busfast.c` is compiled on first use by `emulator/core/native.py` when the machine has a C
compiler. For machines without one, drop a prebuilt here:

```
emulator/native/prebuilt/<sys.platform>-<platform.machine()>/busfast.<ext>
```

`<sys.platform>` / `<platform.machine()>` are the Python values, e.g. `darwin-arm64`,
`linux-x86_64`, `win32-AMD64`. Extension: `.dylib` (macOS), `.so` (Linux), `.dll` (Windows).

Build lines (the file links against nothing — Python supplies the Unicorn entry points):

```sh
cc -O2 -fPIC -shared   -o busfast.so    busfast.c   # Linux
cc -O2 -fPIC -dynamiclib -o busfast.dylib busfast.c # macOS
gcc -O2 -shared        -o busfast.dll   busfast.c   # Windows (mingw)
```

The loader prefers a prebuilt over compiling, and falls back to the pure-Python hooks when
neither is available. `tests/test_native_accel.py` proves both paths boot the image identically.
