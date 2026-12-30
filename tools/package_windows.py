#!/usr/bin/env python3
"""Stage a self-contained Windows build of Comfort Select Dashboard.

Run this from an MSYS2 UCRT64 environment after copying the executable and its
resources into the destination directory.  Only runtime files explicitly
listed below are added; the destination is not otherwise cleaned.
"""

from __future__ import annotations

import argparse
import os
import posixpath
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Sequence


class PackagingError(RuntimeError):
    """A packaging input or output failed validation."""


@dataclass(frozen=True)
class Dependency:
    """One dependency line from ntldd; resolved is None for "not found"."""

    name: str
    resolved: str | None


_ARROW_RE = re.compile(r"^\s*(?P<name>[^=]+?)\s*=>\s*(?P<path>.*?)\s*$")
_ADDRESS_RE = re.compile(r"\s+\(0x[0-9a-fA-F]+\)\s*$")
_DRIVE_PATH_RE = re.compile(r"^[A-Za-z]:[\\/]")
_ABSOLUTE_WINDOWS_PATH_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_])(?:[a-z]:[\\/]|\\\\|//\?/)"
)
# A loaders.cache module-path line is a single quoted token on its own line.
# Attribute, MIME, extension and signature lines always carry more than one
# token (or an empty "" token), so this never matches them.
_MODULE_LINE_RE = re.compile(r'^(?P<indent>\s*)"(?P<path>[^"]+)"\s*$')
_NON_NATIVE_RUNTIMES = {"msys-1.0.dll", "msys-2.0.dll", "cygwin1.dll"}

# Normally these resolve in the Windows system directory.  Accepting their
# unresolved names as well is useful for ntldd versions which do not model all
# of the Windows DLL search paths.  When packaging runs on Windows,
# windows_system_dll_exists() recognizes any such file automatically, so this
# curated set is only the fallback for the platform-independent tests, which
# run where no Windows system directory is present.  Third-party runtime DLLs
# are not listed.
_WINDOWS_SYSTEM_DLLS = {
    "advapi32.dll",
    "azureattestmanager.dll",
    "azureattestnormal.dll",
    "bcrypt.dll",
    "bcryptprimitives.dll",
    "cfgmgr32.dll",
    "combase.dll",
    "comdlg32.dll",
    "crypt32.dll",
    "d3d11.dll",
    "d3d12.dll",
    "dbghelp.dll",
    "dwmapi.dll",
    "dxgi.dll",
    "gdi32.dll",
    "gdiplus.dll",
    "hid.dll",
    "imm32.dll",
    "iphlpapi.dll",
    "kernel.appcore.dll",
    "kernel32.dll",
    "mpr.dll",
    "msacm32.dll",
    "msvcrt.dll",
    "msvcp_win.dll",
    "ncrypt.dll",
    "netapi32.dll",
    "ntdll.dll",
    "hvsifiletrust.dll",
    "ole32.dll",
    "oleacc.dll",
    "oleaut32.dll",
    "opengl32.dll",
    "pdh.dll",
    "pdmutilities.dll",
    "powrprof.dll",
    "profapi.dll",
    "psapi.dll",
    "rpcrt4.dll",
    "sechost.dll",
    "secur32.dll",
    "setupapi.dll",
    "shell32.dll",
    "shlwapi.dll",
    "sspicli.dll",
    "ucrtbase.dll",
    "user32.dll",
    "userenv.dll",
    "usp10.dll",
    "uxtheme.dll",
    "version.dll",
    "winhttp.dll",
    "winmm.dll",
    "winspool.drv",
    "wintrust.dll",
    "wpaxholder.dll",
    "ws2_32.dll",
    "wtsapi32.dll",
    "wtdccm.dll",
    "wtdsensor.dll",
}


def dll_basename(path: str) -> str:
    """Return a basename regardless of whether path uses / or backslashes."""

    return path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]


def _path_key(path: str | os.PathLike[str]) -> str:
    """Normalize a Windows or MSYS path for case-insensitive comparisons."""

    value = os.fspath(path).strip()
    if value.startswith("\\\\?\\"):
        value = value[4:]
    value = value.replace("\\", "/")
    return posixpath.normpath(value).casefold()


def path_is_within(
    path: str | os.PathLike[str], root: str | os.PathLike[str]
) -> bool:
    """Whether path is root or one of its descendants, syntactically."""

    candidate = _path_key(path)
    base = _path_key(root).rstrip("/")
    if not base:  # A POSIX root.
        return candidate.startswith("/")
    return candidate == base or candidate.startswith(base + "/")


def is_api_contract(name: str) -> bool:
    """API-set and extension-set names do not need to be shipped."""

    basename = dll_basename(name).casefold()
    return basename.startswith(("api-", "ext-"))


def is_windows_system_path(path: str, windows_root: str | None = None) -> bool:
    """Recognize System32, SysWOW64, and WinSxS paths case-insensitively."""

    roots = [windows_root] if windows_root else [
        os.environ.get("SystemRoot"),
        os.environ.get("windir"),
        r"C:\Windows",
    ]
    for root in roots:
        if not root:
            continue
        for system_dir in ("system32", "syswow64", "winsxs"):
            if path_is_within(path, str(Path(root) / system_dir)):
                return True
    return False


def windows_system_dll_exists(name: str, windows_root: str | None = None) -> bool:
    """Whether an unresolved DLL is a real file in a Windows system directory.

    ntldd under MSYS2 reports some genuine System32 components (for example the
    WinTrust delegates and the Azure attestation libraries) as "not found"
    because it does not model every Windows DLL search rule.  When packaging
    runs on Windows the file is nonetheless present, so a case-insensitive
    filesystem lookup recognizes it as operating-system supplied without
    maintaining a hand-curated allowlist.  On other platforms the system
    directory is absent and this returns False, leaving _WINDOWS_SYSTEM_DLLS as
    the fallback.
    """

    basename = dll_basename(name)
    if not basename.casefold().endswith(".dll"):
        return False
    target = basename.casefold()
    roots = [windows_root] if windows_root else [
        os.environ.get("SystemRoot"),
        os.environ.get("windir"),
        r"C:\Windows",
    ]
    checked: set[str] = set()
    for root in roots:
        if not root:
            continue
        for system_dir in ("System32", "SysWOW64"):
            directory = Path(root) / system_dir
            key = _path_key(directory)
            if key in checked:
                continue
            checked.add(key)
            try:
                entries = os.listdir(directory)
            except OSError:
                continue
            if any(entry.casefold() == target for entry in entries):
                return True
    return False


def is_allowed_runtime_dll(path: str, allowed_roots: Iterable[str]) -> bool:
    """Only true DLLs below an approved runtime directory may be copied."""

    if not dll_basename(path).casefold().endswith(".dll"):
        return False
    return any(path_is_within(path, root) for root in allowed_roots)


def parse_ntldd_output(output: str) -> list[Dependency]:
    """Parse normal and recursive ntldd output without assuming indentation.

    ntldd prints root modules without an arrow; those lines are deliberately
    ignored.  Both resolved lines with an address suffix and "=> not found"
    lines are retained.
    """

    dependencies: list[Dependency] = []
    for line in output.splitlines():
        match = _ARROW_RE.match(line)
        if not match:
            continue
        name = match.group("name").strip()
        resolved = _ADDRESS_RE.sub("", match.group("path").strip()).strip()
        if not name:
            continue
        dependencies.append(
            Dependency(name, None if resolved.casefold() == "not found" else resolved)
        )
    return dependencies


def check_duplicate_basenames(paths: Iterable[str]) -> None:
    """Reject ambiguous DLL names, while accepting repeated identical paths."""

    seen: dict[str, tuple[str, str]] = {}
    for path in paths:
        basename = dll_basename(path).casefold()
        key = _path_key(path)
        previous = seen.get(basename)
        if previous and previous[0] != key:
            raise PackagingError(
                f"duplicate DLL basename {basename!r} resolves to both "
                f"{previous[1]!r} and {path!r}"
            )
        seen[basename] = (key, path)


def runtime_dependency_paths(
    dependencies: Iterable[Dependency],
    allowed_roots: Sequence[str],
    convert_path: Callable[[str], str] | None = None,
    system_dll_present: Callable[[str], bool] | None = None,
    allowed_basenames: frozenset[str] = frozenset(),
) -> list[str]:
    """Validate ntldd records and return the non-system DLLs to stage.

    convert_path turns ntldd's Windows paths into paths understood by the
    running Python interpreter.  It defaults to identity for pure fixtures.

    system_dll_present reports whether an unresolved import is a genuine
    operating-system DLL.  It defaults to windows_system_dll_exists, which
    inspects the live Windows system directory; tests inject a deterministic
    stand-in.

    allowed_basenames holds casefolded DLL basenames already staged in the
    destination.  The final self-containment scan passes the names present in
    dist so that a dependency ntldd resolves to its build-tree origin still
    counts as bundled: ntldd resolves a gdk-pixbuf loader's private chain
    (librsvg-2-2.dll, libxml2-16.dll, ...) to MINGW_PREFIX even once a copy
    sits in dist, so trusting its resolved path alone would reject a package
    that is in fact complete.
    """

    convert = convert_path or (lambda path: path)
    is_system_dll = system_dll_present or windows_system_dll_exists
    unresolved: list[str] = []
    rejected: list[str] = []
    candidates: list[tuple[str, str]] = []

    for dependency in dependencies:
        name = dll_basename(dependency.name)
        if name.casefold() in _NON_NATIVE_RUNTIMES:
            raise PackagingError(f"non-native MSYS runtime dependency: {name}")
        if is_api_contract(name):
            continue
        if dependency.resolved is None:
            if (
                name.casefold() not in _WINDOWS_SYSTEM_DLLS
                and not is_system_dll(name)
                and not any(
                    existing.casefold() == name.casefold() for existing in unresolved
                )
            ):
                unresolved.append(name)
            continue
        if is_windows_system_path(dependency.resolved):
            continue
        candidates.append((name, convert(dependency.resolved)))

    # A single basename may be reported at several locations across the scanned
    # targets.  The final validation scan in particular sees a DLL both at its
    # staged copy inside dist and at the original build-tree location, because a
    # loader in a dist subdirectory resolves its imports there once dist runs
    # out of candidates.  Prefer the copy inside an approved root -- that is the
    # one that ships -- and only treat two equally ranked, distinct locations as
    # a genuine ambiguity.
    chosen: dict[str, str] = {}
    for name, path in candidates:
        key = name.casefold()
        current = chosen.get(key)
        if current is None:
            chosen[key] = path
            continue
        path_allowed = is_allowed_runtime_dll(path, allowed_roots)
        current_allowed = is_allowed_runtime_dll(current, allowed_roots)
        if path_allowed and not current_allowed:
            chosen[key] = path
        elif current_allowed and not path_allowed:
            continue
        elif _path_key(current) != _path_key(path):
            raise PackagingError(
                f"duplicate DLL basename {key!r} resolves to both "
                f"{current!r} and {path!r}"
            )

    selected: dict[str, str] = {}
    for name, path in chosen.items():
        if is_allowed_runtime_dll(path, allowed_roots):
            selected.setdefault(_path_key(path), path)
        elif name not in allowed_basenames:
            rejected.append(f"{dll_basename(path)} => {path}")

    problems: list[str] = []
    if unresolved:
        problems.append("unresolved non-system imports: " + ", ".join(unresolved))
    if rejected:
        problems.append(
            "DLLs outside Windows, MINGW_PREFIX, or approved Conan directories:\n  "
            + "\n  ".join(rejected)
        )
    if problems:
        raise PackagingError("\n".join(problems))
    return list(selected.values())


def validate_loaders_cache(cache: str) -> None:
    """A cache must use relative module paths and include the SVG loader."""

    if "pixbufloader_svg" not in cache.casefold():
        raise PackagingError("loaders.cache does not contain pixbufloader_svg")

    # Only the module-path lines must be relocatable.  Checking the whole file
    # would misread a loader's magic signature -- such as the XPM loader's
    # "/* XPM */" line or a pattern containing escaped backslashes -- as an
    # absolute path.  A native query tool normally emits drive-letter paths;
    # an absolute POSIX/MSYS path from a different query implementation would
    # be just as non-relocatable, so both are rejected.
    for line in cache.splitlines():
        match = _MODULE_LINE_RE.match(line)
        if not match:
            continue
        module_path = match.group("path")
        if _ABSOLUTE_WINDOWS_PATH_RE.search(module_path):
            raise PackagingError("loaders.cache contains an absolute Windows path")
        if module_path.startswith("/"):
            raise PackagingError("loaders.cache contains an absolute module path")


def relativize_loader_paths(cache: str, loaders: Sequence[Path], dist: Path) -> str:
    """Rewrite each module path to the staged loader's dist-relative location.

    gdk-pixbuf-query-loaders derives the module path from its build-time
    GDK_PIXBUF_RELOCATABLE setting and from how MSYS resolves the working
    directory, so it may emit absolute Windows, absolute POSIX, or
    extra-prefixed relative paths.  Any of those is non-relocatable or wrong in
    the staged tree.  Because the cache records exactly the loaders passed on
    the command line, each module line is rewritten to the known dist-relative
    POSIX path for that loader basename, leaving comments and attribute lines
    untouched.
    """

    by_basename: dict[str, str] = {}
    for loader in loaders:
        by_basename[loader.name.casefold()] = loader.relative_to(dist).as_posix()

    rewritten: list[str] = []
    for line in cache.splitlines():
        match = _MODULE_LINE_RE.match(line)
        if match and match.group("path").casefold().endswith(".dll"):
            basename = dll_basename(match.group("path")).casefold()
            relative = by_basename.get(basename)
            if relative is None:
                raise PackagingError(
                    "loaders.cache references an unknown module: "
                    + match.group("path")
                )
            rewritten.append(f'{match.group("indent")}"{relative}"')
        else:
            rewritten.append(line)

    result = "\n".join(rewritten)
    if cache.endswith("\n"):
        result += "\n"
    return result


def _run(
    command: Sequence[str | os.PathLike[str]],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    printable = [os.fspath(part) for part in command]
    try:
        result = subprocess.run(
            printable,
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError as error:
        raise PackagingError(f"could not run {printable[0]}: {error}") from error
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        raise PackagingError(
            f"command failed ({result.returncode}): {' '.join(printable)}"
            + (f"\n{detail}" if detail else "")
        )
    return result


def _require_tool(name: str) -> None:
    if shutil.which(name) is None:
        raise PackagingError(f"required tool not found on PATH: {name}")


def _host_path(value: str | os.PathLike[str]) -> Path:
    """Convert between native Windows and MSYS Python path representations."""

    text = os.fspath(value)
    needs_posix = os.name != "nt" and (
        bool(_DRIVE_PATH_RE.match(text)) or text.startswith("\\\\")
    )
    needs_windows = (
        os.name == "nt" and text.startswith("/") and not _DRIVE_PATH_RE.match(text)
    )
    if needs_posix or needs_windows:
        cygpath = shutil.which("cygpath")
        if not cygpath:
            raise PackagingError(f"cygpath is required to interpret {text!r}")
        mode = "-u" if needs_posix else "-w"
        text = _run([cygpath, mode, text]).stdout.strip()
    return Path(text).expanduser().resolve()


def _environment_with_paths(
    paths: Iterable[Path], base: dict[str, str] | None = None
) -> dict[str, str]:
    env = dict(base or os.environ)
    entries = [str(path) for path in paths]
    old_path = env.get("PATH")
    if old_path:
        entries.append(old_path)
    env["PATH"] = os.pathsep.join(entries)
    return env


def _pkg_config_variable(name: str) -> str:
    result = _run(["pkg-config", f"--variable={name}", "gdk-pixbuf-2.0"])
    value = result.stdout.strip()
    if not value:
        raise PackagingError(f"pkg-config returned an empty {name}")
    return value


def _stage_pixbuf_loaders(prefix: Path, dist: Path) -> tuple[list[Path], Path]:
    binary_version = _pkg_config_variable("gdk_pixbuf_binary_version")
    if not re.fullmatch(r"[A-Za-z0-9._-]+", binary_version) or binary_version in {
        ".",
        "..",
    }:
        raise PackagingError(f"unsafe gdk-pixbuf binary version: {binary_version!r}")
    source_dir = _host_path(_pkg_config_variable("gdk_pixbuf_moduledir"))
    if not source_dir.is_dir():
        raise PackagingError(f"GDK-pixbuf loader directory is missing: {source_dir}")

    loaders = sorted(
        (
            path
            for path in source_dir.iterdir()
            if path.is_file() and path.suffix.casefold() == ".dll"
        ),
        key=lambda path: path.name.casefold(),
    )
    if not loaders:
        raise PackagingError(f"no GDK-pixbuf loaders installed in {source_dir}")
    if not any(path.name.casefold() == "pixbufloader_svg.dll" for path in loaders):
        raise PackagingError("the installed GDK-pixbuf loaders do not include SVG")

    loader_dir = dist / "lib" / "gdk-pixbuf-2.0" / binary_version / "loaders"
    loader_dir.mkdir(parents=True, exist_ok=True)
    staged: list[Path] = []
    for source in loaders:
        destination = loader_dir / source.name
        shutil.copy2(source, destination)
        staged.append(destination)
    return staged, loader_dir.parent / "loaders.cache"


def _scan_ntldd(
    targets: Sequence[Path], env: dict[str, str]
) -> tuple[list[Dependency], list[str]]:
    dependencies: list[Dependency] = []
    diagnostics: list[str] = []
    for target in targets:
        result = _run(["ntldd", "-R", target], env=env)
        output = result.stdout
        if result.stderr:
            output += ("\n" if output and not output.endswith("\n") else "") + result.stderr
        dependencies.extend(parse_ntldd_output(output))
        diagnostics.append(f"=== ntldd -R {target} ===\n{output.rstrip()}\n")
    return dependencies, diagnostics


def _copy_runtime_dependencies(
    targets: Sequence[Path],
    dist: Path,
    allowed_roots: Sequence[Path],
    env: dict[str, str],
) -> None:
    dependencies, _ = _scan_ntldd(targets, env)
    paths = runtime_dependency_paths(
        dependencies,
        [str(path) for path in allowed_roots],
        convert_path=lambda path: str(_host_path(path)),
    )
    for raw_path in paths:
        source = Path(raw_path)
        if not source.is_file():
            raise PackagingError(f"ntldd resolved a missing DLL: {source}")
        if source.suffix.casefold() != ".dll":
            raise PackagingError(f"refusing to copy a non-DLL dependency: {source}")
        shutil.copy2(source, dist / source.name)


def _regenerate_loaders_cache(
    dist: Path,
    prefix: Path,
    loaders: Sequence[Path],
    cache: Path,
    env: dict[str, str],
) -> None:
    helper_source = prefix / "bin" / "gdk-pixbuf-query-loaders.exe"
    if not helper_source.is_file():
        raise PackagingError(f"missing helper: {helper_source}")
    helper = dist / helper_source.name
    shutil.copy2(helper_source, helper)
    try:
        relative_loaders = [path.relative_to(dist).as_posix() for path in loaders]
        result = _run([helper, *relative_loaders], cwd=dist, env=env)
        relocatable = relativize_loader_paths(result.stdout, loaders, dist)
        cache.write_text(relocatable, encoding="utf-8")
        validate_loaders_cache(relocatable)
    finally:
        helper.unlink(missing_ok=True)


def _stage_schemas(prefix: Path, dist: Path) -> None:
    source_dir = prefix / "share" / "glib-2.0" / "schemas"
    if not source_dir.is_dir():
        raise PackagingError(f"schema directory is missing: {source_dir}")
    sources = sorted(
        path
        for path in source_dir.rglob("*")
        if path.is_file()
        and (path.name.endswith(".gschema.xml") or path.name.endswith(".gschema.override"))
    )
    if not sources:
        raise PackagingError(f"no GLib schemas installed in {source_dir}")

    destination_dir = dist / "share" / "glib-2.0" / "schemas"
    destination_dir.mkdir(parents=True, exist_ok=True)
    destinations: dict[str, Path] = {}
    for source in sources:
        key = source.name.casefold()
        if key in destinations:
            raise PackagingError(f"duplicate GLib schema basename: {source.name}")
        destinations[key] = source
        shutil.copy2(source, destination_dir / source.name)
    _run(["glib-compile-schemas", "--strict", destination_dir])


def _copy_tree(source: Path, destination: Path, *, fontconfig: bool = False) -> None:
    if not source.is_dir():
        raise PackagingError(f"required runtime directory is missing: {source}")
    ignore = None
    if fontconfig:
        ignore = shutil.ignore_patterns("cache", "cache.d", "*.cache-[0-9]", ".uuid")
    shutil.copytree(source, destination, dirs_exist_ok=True, ignore=ignore)


def _stage_icons_and_fonts(prefix: Path, dist: Path, repository: Path) -> None:
    icon_root = prefix / "share" / "icons"
    for theme in ("Adwaita", "AdwaitaLegacy", "hicolor"):
        _copy_tree(icon_root / theme, dist / "share" / "icons" / theme)

    app_icon = repository / "resources" / "de.speedprog.comfort-select-dashboard.svg"
    if not app_icon.is_file():
        raise PackagingError(f"application icon is missing: {app_icon}")
    app_icon_destination = (
        dist
        / "share"
        / "icons"
        / "hicolor"
        / "scalable"
        / "apps"
        / app_icon.name
    )
    app_icon_destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(app_icon, app_icon_destination)

    updater = shutil.which("gtk-update-icon-cache")
    if updater:
        for theme in ("Adwaita", "AdwaitaLegacy", "hicolor"):
            _run([updater, "--force", "--quiet", dist / "share" / "icons" / theme])

    _copy_tree(prefix / "etc" / "fonts", dist / "etc" / "fonts", fontconfig=True)
    _copy_tree(
        prefix / "share" / "fontconfig" / "conf.avail",
        dist / "share" / "fontconfig" / "conf.avail",
        fontconfig=True,
    )


def _discover_conan_bin_dirs(extra_dirs: Iterable[str]) -> list[Path]:
    """Allow only Conan package bin directories, never the whole cache."""

    candidates = list(extra_dirs)
    conan_home = os.environ.get("CONAN_HOME")
    if not conan_home and shutil.which("conan"):
        output = _run(["conan", "config", "home"]).stdout.strip()
        if output:
            conan_home = output.splitlines()[-1]

    directories: dict[str, Path] = {}
    for candidate in candidates:
        path = _host_path(candidate)
        directories[str(path).casefold()] = path

    if conan_home:
        home = _host_path(conan_home)
        package_cache = home / "p"
        if package_cache.is_dir():
            for path in package_cache.glob("*/p/bin"):
                if path.is_dir():
                    resolved = path.resolve()
                    directories[str(resolved).casefold()] = resolved
    return list(directories.values())


def _write_readme(dist: Path, executable_name: str) -> None:
    text = f"""Comfort Select Dashboard for Windows
====================================

This archive is self-contained. No MSYS2 installation is needed on the target
computer.

Run {executable_name} with the archive root as the working directory (the
default when double-clicking it in Explorer). Keep the DLLs and the etc, lib,
resources, and share directories with the executable.

WINDOWS-DEPENDENCIES.txt records the final dependency scan for diagnostics.
"""
    (dist / "README-WINDOWS.txt").write_text(text, encoding="utf-8")


def package(args: argparse.Namespace) -> None:
    source_exe = Path(args.exe).expanduser().resolve()
    if not source_exe.is_file():
        raise PackagingError(f"executable is missing: {source_exe}")
    if source_exe.suffix.casefold() != ".exe":
        raise PackagingError(f"not a Windows executable: {source_exe}")

    prefix_value = os.environ.get("MINGW_PREFIX")
    if not prefix_value:
        raise PackagingError("MINGW_PREFIX is not set; run in the MSYS2 UCRT64 environment")
    prefix = _host_path(prefix_value)
    if not prefix.is_dir():
        raise PackagingError(f"MINGW_PREFIX does not exist: {prefix}")

    _require_tool("ntldd")
    _require_tool("pkg-config")
    _require_tool("glib-compile-schemas")

    dist = Path(args.dist).expanduser().resolve()
    if dist.exists() and not dist.is_dir():
        raise PackagingError(f"destination is not a directory: {dist}")
    dist.mkdir(parents=True, exist_ok=True)
    staged_exe = dist / source_exe.name
    shutil.copy2(source_exe, staged_exe)

    conan_dirs = _discover_conan_bin_dirs(args.conan_dir)
    allowed_roots = [prefix, *conan_dirs]
    build_env = _environment_with_paths([prefix / "bin", *conan_dirs])

    loaders, cache = _stage_pixbuf_loaders(prefix, dist)
    targets = [staged_exe, *loaders]
    _copy_runtime_dependencies(targets, dist, allowed_roots, build_env)

    runtime_env = _environment_with_paths([dist], build_env)
    _regenerate_loaders_cache(dist, prefix, loaders, cache, runtime_env)
    _stage_schemas(prefix, dist)
    repository = Path(__file__).resolve().parent.parent
    _stage_icons_and_fonts(prefix, dist, repository)
    _write_readme(dist, staged_exe.name)

    # Save the diagnostic before validation so a failed final scan still leaves
    # actionable output.  Every non-system dependency must now be bundled in
    # dist, either resolved there or present as a staged top-level copy.
    final_dependencies, diagnostic_sections = _scan_ntldd(targets, runtime_env)
    report = (
        "Final Windows dependency scan (destination directory is first in PATH).\n"
        "Windows system DLLs are supplied by the operating system.\n\n"
        + "\n".join(diagnostic_sections)
    )
    (dist / "WINDOWS-DEPENDENCIES.txt").write_text(report, encoding="utf-8")
    staged_basenames = frozenset(path.name.casefold() for path in dist.glob("*.dll"))
    runtime_dependency_paths(
        final_dependencies,
        [str(dist)],
        convert_path=lambda path: str(_host_path(path)),
        allowed_basenames=staged_basenames,
    )


def _argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", required=True, help="built comfort_select_dashboard.exe")
    parser.add_argument("--dist", required=True, help="existing/new staging directory")
    parser.add_argument(
        "--conan-dir",
        action="append",
        default=[],
        metavar="BIN_DIR",
        help=(
            "additional Conan package bin directory whose DLLs may be staged; "
            "repeatable (cache package bin directories are discovered automatically)"
        ),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _argument_parser().parse_args(argv)
    try:
        package(args)
    except PackagingError as error:
        print(f"package_windows.py: error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
