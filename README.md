# Comfort Select Dashboard

A desktop app (built with C++ and GTKmm 4) to sync and display measurements from the Comfort Select Comfort Select scale.

## Getting Started

### Windows Driver Setup (Crucial!)
Because the scale uses a custom USB protocol, Windows by default might load a proprietary driver that blocks libusb.
To fix this:
1. Grab Zadig from https://zadig.akeo.ie/
2. Plug the scale into your PC.
3. Open Zadig, click `Options > List All Devices`
4. Pick the `SOEHNLE - Comfort Select` device.
5. Set the target driver to `WinUSB` and click **Replace Driver**.

The dashboard depends on [`libscale`](https://github.com/SpeedProg/libscale), which is consumed as
a local Conan package. The `libscale/` directory is a gitignored clone of the public repository,
pinned to the release tag matching `requires("libscale/<version>")` in `conanfile.py`. Clone it
once per machine before building the app:

```bash
git clone --branch v0.1.1 https://github.com/SpeedProg/libscale.git libscale
```

### Quick Build (Linux)
Linux targets link with LLD; install it first (`sudo apt install lld`).

```bash
conan profile detect --force   # once per machine
conan create libscale --build=missing -s build_type=Release
conan install . --build=missing -s build_type=Release
cmake --preset conan-release
cmake --build --preset conan-release
```

The binary is written to `build/Release/src/gui/comfort_select_dashboard`. Run the tests from
the build directory:

```bash
cd build/Release && ctest --output-on-failure
```

### Windows (MSYS2 UCRT64)

> [!WARNING]
> Due to C++ ABI incompatibility with GTKmm and sigc++, **compiling with MSVC is strictly unsupported.** You must use the MSYS2 UCRT64 (or MINGW64) GCC compiler for Windows builds.

```bash
pacman -S mingw-w64-ucrt-x86_64-gtkmm-4.0 mingw-w64-ucrt-x86_64-libusb mingw-w64-ucrt-x86_64-pkg-config
conan profile detect --force   # once per machine
conan create libscale --build=missing -s build_type=Release
conan install . --build=missing -s build_type=Release
cmake --preset conan-release
cmake --build --preset conan-release
```

The Windows release archive is intended to be self-contained: it includes the executable, required
DLLs, and GTK runtime data (`etc`, `lib`, `resources`, and `share`), so the target machine does not
need MSYS2 or Conan. Keep this directory layout together when moving the app. A clean-runner CI
smoke test copies the uploaded package to a path containing spaces and non-ASCII characters, starts
it with a minimal Windows `PATH`, and fails on early exit or DLLs loaded from MSYS2/Conan locations.

Third-party license notices are staged per owning MSYS2 package with a manifest. The Windows package
also contains a source-offer manifest, while corresponding sources for copyleft dependencies are
staged separately for the release source archive.

## Releasing
The dashboard version is defined in `CMakeLists.txt` (`project(ComfortSelectDashboard VERSION 1.0.0)`).
After the Linux, Windows, and Flatpak builds and the Windows and Flatpak startup tests pass, tag the
release:

```bash
git tag v1.0.0
git push origin-github v1.0.0
```

The tag build verifies that the tag matches the project version, then drafts a GitHub Release with
`comfort-select-dashboard-1.0.0-linux-x86_64.tar.xz`,
`comfort-select-dashboard-1.0.0-windows-x86_64.zip`,
`comfort-select-dashboard-1.0.0-sources.tar.xz`, and
`comfort-select-dashboard-1.0.0.flatpak`. The source archive contains the corresponding sources for
copyleft dependencies identified by the source-offer manifest. `SHA256SUMS` covers all of these
archives and the Flatpak bundle. Review the draft and publish it manually.

## Features
* **Auto-Sync:** Auto-detects the scale over USB and syncs data immediately.
* **Local & Private:** Everything is stored offline in an SQLite database (permissions set to `chmod 600`).
* **Cairo Charts:** Nice visual progress line charts drawn with Cairo.
* **Export:** Dump your data to CSV or JSON whenever you want.
