# Developer Guide

Quick notes on how to set up the dev environment, compile, and run tests.

## Dev Environment
The easiest way to work on this is using the VS Code DevContainer. It already has GTK4, libusb, and everything else installed.

If you want to build on your host system manually, you'll need:
* C++20 compiler (GCC 12+ or Clang 15+). **On Windows**, you must use the MSYS2 UCRT64 (or MINGW64) GCC compiler. MSVC is strictly not supported due to GTKmm C++ ABI incompatibility.
* CMake 3.23+
* Conan 2.0+
* Development libs: `libusb-1.0-dev`, `libgtkmm-4.0-dev`, `libudev-dev`
* LLD on Linux (`lld` on Debian/Ubuntu); all Linux targets link with `-fuse-ld=lld`
* Quality tools: `clang-tidy`, `clang-format`

## Building the Code

We use Conan 2 for dependencies and CMake presets.

### 1. Grab Dependencies
Conan is installed as a development dependency inside the workspace's Python virtual environment (`.venv`).

If this is your first time using Conan on this system, you must initialize the default Conan profile first:
```bash
uv run conan profile detect --force
```

The dashboard consumes `libscale` as a local Conan package, so create it once before installing
the app (and re-create it whenever the library changes). The library source is a gitignored clone
of the public repository (https://github.com/SpeedProg/libscale), at the release that
`conanfile.py` requires. The script refuses to touch a clone with uncommitted changes:
```bash
python3 tools/fetch_libscale.py
```
```bash
uv run conan create libscale --build=missing -s build_type=Release
uv run conan install . --build=missing -s build_type=Release
```
Alternatively, you can activate the virtual environment and run the same commands without
`uv run`:
```bash
source .venv/bin/activate
conan create libscale --build=missing -s build_type=Release
conan install . --build=missing -s build_type=Release
```

### 2. Compile
```bash
cmake --preset conan-release
cmake --build build/Release
```
The compiled binary goes to `build/Release/src/gui/comfort_select_dashboard`.

### 3. Working on libscale
The core library lives in [`libscale/`](libscale/README.md) and builds, tests and installs on
its own (no GTK required):

```bash
cd libscale
conan install . -s build_type=Release --build=missing
cmake --preset conan-release
cmake --build --preset conan-release
cd build/Release && ctest --output-on-failure
```

`conan create libscale` (see step 1) builds the library, runs its unit tests and validates the
package with the `test_package/` consumer. See `libscale/README.md` for the full standalone
workflow, publishing and repository-split instructions.

## Windows runtime packaging

The Windows CI setup installs `mingw-w64-ucrt-x86_64-ntldd` with the UCRT64 toolchain. After the
build has copied the executable and UI resources into `dist-win`, the packaging step runs the
following in the MSYS2 UCRT64 shell (`libscale-create.json` comes from the CI `conan create` step):

```bash
python3 tools/package_windows.py --exe build/Release/src/gui/comfort_select_dashboard.exe --dist dist-win
PKG_DIR=$(python3 libscale/tools/parse_pkg.py pkg libscale-create.json)
cp -a "$PKG_DIR/share" dist-win/
python3 libscale/tools/parse_pkg.py licenses libscale-create.json dist-win
python3 tools/stage_windows_licenses.py --dist dist-win
python3 tools/fetch_corresponding_sources.py --dist dist-win --output dist-sources
```

`dist-win` is intended to be self-contained, including runtime DLLs and GTK runtime data rather than
depending on an MSYS2 or Conan installation. License notices are staged per owning MSYS2 package
with a manifest. The source-fetch step also records a source-offer manifest in the Windows package
and collects corresponding sources for copyleft dependencies in `dist-sources`.

CI uploads the binary and source staging directories as separate artifacts. The `smoke-windows` job
downloads the binary artifact onto a fresh Windows runner, copies it to a path containing spaces and
non-ASCII characters, clears GTK/GIO/XDG/fontconfig overrides, and starts it with `GSK_RENDERER=cairo`
and a minimal Windows `PATH`. It requires 15 seconds of uptime and rejects loaded modules from
MSYS2 or Conan directories. Release builds package `dist-sources` as
`comfort-select-dashboard-<version>-sources.tar.xz`; the existing release `SHA256SUMS` includes this
archive alongside the binary archives and Flatpak bundle.

The Flatpak job runs `tools/smoke_test_flatpak.py`, which installs the bundle, starts it on a virtual
display and requires its main window to open and stay open for 15 seconds before the bundle is
uploaded. It installs system-wide, so run it in the CI container rather than on your own system.

## Tests & Quality checks

### Unit Tests
The dashboard build runs `gui_tests` (view model, settings) and the `cli_smoke_test`
integration test against the packaged library:
```bash
cd build/Release
ctest --output-on-failure
```

The library's own suite (calculator, database, device parser, exporter, sync) lives in
`libscale/tests/` and runs through `conan create libscale` or the standalone build above.

### Formatting & Linting
To run the auto-formatter:
```bash
cmake --build build/Release --target format
```
To run static analysis (clang-tidy):
```bash
cmake --build build/Release --target lint
```
Both rewrite files. `format-check` and `lint-check` only report findings.

The CI `quality` job runs `format-check`, `lint-check`, `check-docs`, the packaging script tests,
the AppStream and desktop entry validators, and a build with `-DDASHBOARD_WARNINGS_AS_ERRORS=ON`.
To get the clang tool versions CI uses:
```bash
python3 -m venv build/quality
build/quality/bin/pip install -r tools/requirements-quality.txt
export PATH="$PWD/build/quality/bin:$PATH"
```
Then delete `build/Release/CMakeCache.txt` and configure again so CMake finds them.
To run the packaging script tests:
```bash
python3 -m unittest tools.test_package_windows tools.test_windows_licenses tools.test_versions
```

### Sanitizers
CI also runs the tests under AddressSanitizer and UBSan. After `conan install`, run them locally in a
separate build directory:
```bash
cmake --preset conan-release -B build/asan \
  --toolchain build/Release/generators/conan_toolchain.cmake \
  -DDASHBOARD_SANITIZE=address,undefined
cmake --build build/asan
ctest --test-dir build/asan --output-on-failure
```
Conan packages, including libscale, are not instrumented here. libscale's own CI runs its tests under
AddressSanitizer, UBSan and ThreadSanitizer.

### Workflows and dependencies
The CI `quality` job also runs `actionlint` and `zizmor --offline .github/workflows`. GitHub Actions
are pinned to commits, and Renovate (`renovate.json`) proposes updates for them and for the Conan
packages. The `Dependency Audit` workflow runs `conan audit scan` weekly and when `conanfile.py`
changes. It needs the `CONAN_AUDIT_TOKEN` repository secret.

### Versions
* **Dashboard:** `CMakeLists.txt`, plus the release notes in the AppStream metadata.
* **libscale:** `conanfile.py`, plus the tag and commit in the Flatpak manifest. Renovate proposes
  both together.
* **Other libraries:** Renovate updates `conanfile.py`. Change the version and checksum of the same
  library in the Flatpak manifest by hand. A libscale release can also bring new versions of fmt,
  libusb and sqlite_orm.

CI runs `tools/check_versions.py` to catch any mismatch. To run it locally:
```bash
conan graph info . -s build_type=Release --format=json > build/conan-graph.json
python3 tools/check_versions.py --graph build/conan-graph.json --remote
```

## Privacy & Security
* Never use raw pointer ownership. Use `std::unique_ptr` or `std::shared_ptr`.
* The SQLite DB must always be kept private (`chmod 600`).
