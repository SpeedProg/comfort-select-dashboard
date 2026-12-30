# AGENTS.md

C++20 desktop app: GTKmm 4 GUI (`comfort_select_dashboard`) on top of `libscale`, which talks to a
Comfort Select USB scale via libusb and stores data in SQLite. Conan 2 supplies most libraries;
GTKmm 4 / sigc++-3.0 / fontconfig come from system pkg-config.

`libscale/` is a gitignored clone of the public repository (https://github.com/SpeedProg/libscale),
at the release that `conanfile.py` requires; `python3 tools/fetch_libscale.py` fetches or switches it.
The dashboard consumes it as a local Conan package (`conan create libscale` →
`requires("libscale/<version>")` → `find_package(libscale)`).

## Build & verify (commands verified on Linux)

```bash
conan profile detect --force                                    # first time only
python3 tools/fetch_libscale.py                                 # libscale/ at the required release
conan create libscale --build=missing -s build_type=Release      # builds libscale + its tests + test_package
conan install . --build=missing -s build_type=Release            # dashboard deps (see note)
cmake --preset conan-release
cmake --build --preset conan-release                             # binary: build/Release/src/gui/comfort_select_dashboard
cd build/Release && ctest --output-on-failure                    # gui_tests + cli_smoke_test
```

- `CMakeUserPresets.json` hardcodes `build/Release/generators/CMakePresets.json`, so keep
  `-s build_type=Release` (Conan's default profile is Release) or `--preset conan-release` disappears.
  Re-run `conan create libscale` after changing library code, otherwise the app builds against the
  cached older package.
- Library-only work (no GTKmm required): `cd libscale && conan install . -s build_type=Release
  --build=missing && cmake --preset conan-release && cmake --build --preset conan-release`, then
  `cd build/Release && ctest`. Full library docs live in `libscale/README.md`.
- `cmake --install libscale/build/Release --prefix <dir>` installs the library with headers and a
  CMake package (`find_package(libscale)`, target `libscale::libscale`); the recipe sets the same
  target name for Conan consumers. Add `-DBUILD_SHARED_LIBS=ON` for a versioned shared library.
- Single gtest case: `./build/Release/tests/gui_tests --gtest_filter='DashboardViewModelTest.*'`
  (library cases: `libscale/build/Release/tests/libscale_tests --gtest_filter='CalculatorTest.*'`).
  Tests use in-memory fakes — no scale hardware or display required.
- Debian/Ubuntu deps: `libgtkmm-4.0-dev libusb-1.0-0-dev libudev-dev pkg-config lld` (what CI installs).
- Linux targets link with LLD (`-fuse-ld=lld`; disable with `-DDASHBOARD_USE_LLD=OFF`). CI also
  exports `LDFLAGS=-fuse-ld=lld` so Conan-built packages use it.
- Helper targets (created only when the tool is installed): `format` (clang-format), `lint`
  (run-clang-tidy, **runs with `-fix` and rewrites sources**), `format-check` and `lint-check`
  (report only), `check-docs`, `generate-docs`.
- Compiler warnings come from `cmake/CompilerWarnings.cmake`; call `dashboard_enable_warnings(<target>)`
  (`libscale_enable_warnings` in libscale) for every new target. CI builds with
  `-DDASHBOARD_WARNINGS_AS_ERRORS=ON` (`LIBSCALE_WARNINGS_AS_ERRORS` in libscale).
- Sanitizer builds use `-DDASHBOARD_SANITIZE=address,undefined` in a separate directory such as
  `build/asan` (commands in `DEVELOPER.md`); libscale has `LIBSCALE_SANITIZE`, also with `thread`.
  The CI `sanitizers` jobs run them.
- `tools/requirements-quality.txt` pins the clang-format, clang-tidy, actionlint and zizmor versions
  used by CI. Pin GitHub Actions to a commit with a version comment, give jobs only the permissions
  they need, and set `persist-credentials: false` on checkouts; CI enforces this.
- Do not write version numbers into docs or workflows. libscale's version lives in `conanfile.py` and
  the Flatpak manifest (tag and commit), the dashboard's in `CMakeLists.txt` and the AppStream
  release notes. `tools/check_versions.py` runs in CI and also compares the other Flatpak libraries
  with Conan.
- Renovate (`renovate.json`) updates libscale, Conan packages and actions, but not the other Flatpak
  libraries: change those by hand. `audit.yml` runs `conan audit scan`.
- `DEVELOPER.md` also documents a DevContainer / `uv run conan` workflow.

## Conventions & gotchas

- `.clang-tidy` is strict (`WarningsAsErrors: '*'`): CamelCase classes; `lower_case`
  functions/variables/namespaces. Suppressions use `// NOLINT(check-name): reason`.
- Configure/build only through the Conan presets — no bare `cmake ..` / `make` invocations.
- No raw owning pointers: use `std::unique_ptr` / `std::shared_ptr`.
- Physical metrics use the strong types in `libscale/include/libscale/units.hpp` (`units::Cm`,
  `units::Kg`, ...), not bare numbers.
- Commit messages: capitalized imperative mood, no `feat:` / `fix:` prefixes (see `git log`).
- Library public API in `libscale/include/libscale` needs Doxygen comments on classes/structs/enums
  and public (non-`override`) methods; `libscale/tools/check_documentation.py` enforces this. The
  GUI headers are checked the same way via `tools/check_documentation.py` (`include/gui`).
- `check-docs`/`generate-docs`/`format`/`lint` exist in both projects (registered only when
  libscale is configured standalone).
- Source lists are explicit: add new `.cpp` files to `libscale/CMakeLists.txt` (`LIBSCALE_SOURCES`),
  `libscale/tests/CMakeLists.txt`, `src/gui/CMakeLists.txt`, or `tests/CMakeLists.txt` (the
  `file(GLOB ...)` calls only feed `format`/`lint`).
- CI (`.github/workflows/build.yml`, mirrored in `.forgejo/workflows/build.yml`) builds, packages and
  runs ctest on Linux. The GitHub Windows job also stages a self-contained runtime and corresponding
  sources; `smoke-windows` validates the uploaded package on a fresh runner with a minimal Windows
  `PATH`, cleared GTK/GIO/XDG/fontconfig overrides, a 15-second liveness check, and a ban on loaded
  MSYS2/Conan modules. The Flatpak job starts its bundle and requires the main window
  (`tools/smoke_test_flatpak.py`). The GitHub `quality` job runs
  format-check, lint-check, check-docs, the packaging script tests and the desktop metadata
  validators with warnings as errors; Forgejo does not run it.
- Releases: `v*` tags also run the build workflow's Flatpak job and a `release` job (after the
  Windows smoke test). It checks the tag against the project version in
  `CMakeLists.txt`, stages libscale/third-party license notices into the binary artifacts, and drafts
  a GitHub Release with a Linux `.tar.xz`, Windows `.zip`, Flatpak bundle, corresponding-source
  `.tar.xz` and `SHA256SUMS`. Windows notices are grouped by owning MSYS2 package with a manifest;
  the Windows source-offer manifest identifies the separate source archive for copyleft
  dependencies. Publish the draft manually. The libscale pin is independent of the dashboard release
  version.

## Windows

- Root CMake rejects MSVC with a `FATAL_ERROR` (GTKmm/sigc++ C++ ABI). Use MSYS2 UCRT64 GCC:
  `pacman -S mingw-w64-ucrt-x86_64-gtkmm-4.0`; see the Windows CI job for the Conan profile (GCC + Ninja).
- `tools/package_windows.py` stages DLLs and GTK runtime data into `dist-win`;
  `tools/stage_windows_licenses.py` adds per-package license notices and a manifest; and
  `tools/fetch_corresponding_sources.py` writes the source-offer manifest and `dist-sources`. See
  `DEVELOPER.md` for the packaging commands and clean-runner smoke-test details.
- The scale needs a one-time Zadig WinUSB driver replacement (README).

## Architecture

- `libscale/include/libscale` + `libscale/src/libscale` → the `libscale` library: `HealthManager`
  orchestrates `IDatabaseManager` (sqlite_orm/SQLite), `IScaleDevice` (libusb + hotplug thread),
  `IBioImpedanceCalculator`, and `SyncWorker` (`std::jthread`, cooperative cancellation).
  Empirical formula constants live in the private header `libscale/src/libscale/formula_config.hpp`;
  SQLite serializers and the `libscaleConfig.cmake.in` package template also live under
  `libscale/src` and `libscale/cmake`. Public headers include no third-party dependency (no
  libusb/sigc++/GTKmm), so the library installs and is consumed on its own.
  The version is set in `libscale/CMakeLists.txt` (`project(libscale VERSION ...)`); releases after
  0.1.2 read it from there in the Conan recipe too.
- `include/gui` + `src/gui` → GTKmm app. `MainWindow` binds widgets by ID from `ui/main_window.ui`
  (Gtk::Builder); range/data logic is in `DashboardViewModel` (MVVM); charts are custom Cairo
  (`graph.cpp`).
- GTK is not thread-safe: background sync results must be bridged to the main loop via
  `Glib::Dispatcher` (documented in `worker.hpp`), never by touching widgets from the worker.
- UI/CSS are runtime files, not compiled resources: `find_resource()` searches cwd, `../ui`, etc.;
  CMake copies `ui/main_window.ui` and `src/gui/style.css` into the build tree at configure time.
- App state: `~/.local/share/libscale/` — `data.db` (kept `chmod 600`), `settings.json`,
  `app.log`. Single instance enforced by GApplication ID `de.speedprog.comfort-select-dashboard`,
  which matches the Flatpak, desktop entry and AppStream identifiers.
- Flatpak manifest `de.speedprog.comfort-select-dashboard.yml` pins all dependencies itself and is
  built in CI. It builds libscale as its own cmake-ninja module from a pinned `git` source of the
  public repository (no Conan inside the sandbox). The dashboard module sets `DASHBOARD_USE_LLD=OFF`
  because the sandbox does not provide LLD. `libscaleConfig.cmake`
  resolves libusb through its CMake package or falls back to pkg-config.
