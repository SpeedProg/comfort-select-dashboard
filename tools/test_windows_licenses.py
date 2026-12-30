#!/usr/bin/env python3
"""Offline tests for Windows license and corresponding-source staging."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import tempfile
import unittest
from unittest import mock

from tools import fetch_corresponding_sources as fetch
from tools import stage_windows_licenses as stage


GLIB = "mingw-w64-ucrt-x86_64-glib2"
GCC = "mingw-w64-ucrt-x86_64-libstdc++"
QUADMATH = "mingw-w64-ucrt-x86_64-libquadmath"
ZSTD_SOURCE = b"\x28\xb5\x2f\xfd" + b"exact source fixture\n"
XZ_SOURCE = b"\xfd7zXZ\x00" + b"fallback source fixture\n"
SIGNATURE = b"fake detached signature\n"
SRCINFO = "pkgbase = mingw-w64-glib2\npkgver = 2.80.0\npkgrel = 1\n"


def write(path: Path, content: bytes | str = b"payload\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, str):
        path.write_text(content, encoding="utf-8")
    else:
        path.write_bytes(content)
    return path


class FakeCygpath:
    """Map a virtual /ucrt64 prefix to a native temporary test directory."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.calls = []

    def windows(self, path) -> Path:
        value = str(path)
        self.calls.append(("-w", value))
        posix = PurePosixPath(value)
        if posix == PurePosixPath("/ucrt64"):
            return self.root
        try:
            relative = posix.relative_to("/ucrt64")
        except ValueError as exc:
            raise AssertionError("unexpected cygpath -w input: %s" % value) from exc
        return self.root.joinpath(*relative.parts)

    def posix(self, path) -> PurePosixPath:
        value = str(path)
        self.calls.append(("-u", value))
        if value.startswith("/ucrt64"):
            return PurePosixPath(value)
        relative = Path(path).relative_to(self.root)
        return PurePosixPath("/ucrt64").joinpath(*relative.parts)


class FakePacman:
    def __init__(self, root: Path, owners, metadata, package_files, paths=None) -> None:
        self.root = root
        self.owners = owners
        self.metadata_by_package = metadata
        self.files_by_package = package_files
        self.paths = paths
        self.owner_queries = []

    def owner(self, installed_path: Path) -> str:
        query_path = self.paths.to_posix(installed_path) if self.paths is not None else PurePosixPath(installed_path.as_posix())
        query = query_path.as_posix()
        self.owner_queries.append(query)
        owners = self.owners.get(query, [])
        if not owners:
            raise stage.StageError("unowned staged file %s" % query)
        if len(owners) != 1:
            raise stage.StageError("ambiguous ownership for %s" % query)
        return owners[0]

    def metadata(self, package: str):
        return dict(self.metadata_by_package[package])

    def package_files(self, package: str):
        return list(self.files_by_package[package])


def package_metadata(package=GLIB, base="mingw-w64-glib2", license_metadata="spdx:LGPL-2.1-or-later"):
    return {
        "name": package,
        "version": "2.80.0-1",
        "base": base,
        "license_metadata": license_metadata,
        "homepage": "https://example.invalid/project",
    }


class StagingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.root = self.base / "ucrt64"
        self.dist = self.base / "dist-win"

    def fake_for(self, package=GLIB, metadata=None, legal_files=(), paths=None):
        package = package or GLIB
        metadata = metadata or package_metadata(package=package)
        payload = [self.root / "bin/library.dll", self.root / "share/icons/hicolor/index.theme"]
        for path in payload:
            write(path)
        legal_files = [write(self.root / relative) for relative in legal_files]
        owners = {
            (paths.to_posix(path).as_posix() if paths is not None else path.as_posix()): [package]
            for path in payload
        }
        for staged_relative in ("bin/library.dll", "share/icons/hicolor/index.theme"):
            write(self.dist / staged_relative)
        listed_files = [
            paths.to_posix(path) if paths is not None else path
            for path in payload + legal_files
        ]
        fake = FakePacman(
            self.root,
            owners,
            {package: metadata},
            {package: listed_files},
            paths,
        )
        return fake

    def test_discovery_stages_canonical_tree_and_named_notices(self) -> None:
        fake = self.fake_for(
            legal_files=(
                "share/licenses/glib2/COPYING",
                "share/licenses/glib2/nested/terms.txt",
                "share/doc/glib2/COPYRIGHT",
                "patents/LICENSE-MIT",
            )
        )
        write(self.dist / "comfort_select_dashboard.exe", "application\n")
        write(self.dist / "resources/main_window.ui", "project ui\n")
        write(self.dist / "share/licenses/THIRD-PARTY-NOTICES.txt", "Conan notices\n")

        manifest = stage.stage_licenses(self.dist, fake, self.root)
        package_root = self.dist / "share/licenses/msys2" / GLIB
        self.assertTrue((package_root / "share/licenses/glib2/COPYING").is_file())
        self.assertTrue((package_root / "share/licenses/glib2/nested/terms.txt").is_file())
        self.assertTrue((package_root / "share/doc/glib2/COPYRIGHT").is_file())
        self.assertTrue((package_root / "patents/LICENSE-MIT").is_file())

        package = manifest["packages"][0]
        self.assertEqual(package["version"], "2.80.0-1")
        self.assertEqual(package["base"], "mingw-w64-glib2")
        self.assertEqual(package["license_metadata"], "spdx:LGPL-2.1-or-later")
        self.assertEqual(package["homepage"], "https://example.invalid/project")
        self.assertEqual(len(package["license_files"]), 4)
        self.assertTrue(package["corresponding_source"]["required"])
        self.assertEqual(
            package["corresponding_source"]["candidates"][0],
            "https://repo.msys2.org/mingw/sources/mingw-w64-glib2-2.80.0-1.src.tar.zst",
        )
        files = {entry["path"]: entry for entry in manifest["files"]}
        icon = files["share/icons/hicolor/index.theme"]
        self.assertEqual(icon["package"], GLIB)
        self.assertEqual(icon["sha256"], hashlib.sha256(b"payload\n").hexdigest())
        self.assertEqual(files["comfort_select_dashboard.exe"]["package"], "project")
        self.assertEqual(files["share/licenses/THIRD-PARTY-NOTICES.txt"]["package"], "conan")
        self.assertIn("share/licenses/msys2/MSYS2-NOTICES.txt", files)
        self.assertNotIn("share/licenses/msys2/manifest.json", files)

        index = (self.dist / "share/licenses/NOTICE-INDEX.txt").read_text(encoding="utf-8")
        self.assertIn("THIRD-PARTY-NOTICES.txt", index)
        self.assertIn("msys2/MSYS2-NOTICES.txt", index)
        self.assertTrue(all("\\" not in entry["path"] for entry in manifest["files"]))

    def test_package_without_own_license_gets_canonical_text(self) -> None:
        metadata = package_metadata(
            package=GLIB, base="mingw-w64-glib2", license_metadata="LGPL-2.1-or-later"
        )
        fake = self.fake_for(metadata=metadata, legal_files=())

        manifest = stage.stage_licenses(self.dist, fake, self.root)

        package = manifest["packages"][0]
        license_files = package["license_files"]
        self.assertEqual(len(license_files), 1)
        self.assertEqual(license_files[0]["origin"], "canonical-spdx")
        staged = self.dist / "share/licenses/msys2" / GLIB / "LGPL-2.1-or-later.txt"
        self.assertTrue(staged.is_file())
        self.assertIn(
            "GNU LESSER GENERAL PUBLIC LICENSE", staged.read_text(encoding="utf-8")
        )
        notices = (self.dist / "share/licenses/msys2/MSYS2-NOTICES.txt").read_text(
            encoding="utf-8"
        )
        self.assertIn("canonical SPDX license text", notices)

    def test_native_python_uses_cygpath_for_files_pacman_and_manifest(self) -> None:
        converter = FakeCygpath(self.root)
        paths = stage.MsysPaths("/ucrt64", converter)
        fake = self.fake_for(
            legal_files=("share/licenses/glib2/COPYING",),
            paths=paths,
        )

        manifest = stage.stage_licenses(self.dist, fake, paths=paths)

        self.assertEqual(paths.root, self.root)
        self.assertEqual(manifest["environment"]["msys_root"], "/ucrt64")
        self.assertEqual(
            fake.owner_queries,
            ["/ucrt64/bin/library.dll", "/ucrt64/share/icons/hicolor/index.theme"],
        )
        files = {entry["path"]: entry for entry in manifest["files"]}
        self.assertEqual(files["bin/library.dll"]["source_path"], "/ucrt64/bin/library.dll")
        license_file = manifest["packages"][0]["license_files"][0]
        self.assertEqual(
            license_file["source_path"],
            "/ucrt64/share/licenses/glib2/COPYING",
        )
        self.assertIn(("-w", "/ucrt64"), converter.calls)
        # Only the root is converted by a process; everything below is derived.
        self.assertEqual(converter.calls, [("-u", "/ucrt64"), ("-w", "/ucrt64")])

    def test_unusual_paths_still_use_cygpath(self) -> None:
        converter = FakeCygpath(self.root)
        paths = stage.MsysPaths("/ucrt64", converter)
        for name in ("a:b", "a\\b", "trailing.", "\uf03a", "../ucrt64/x"):
            with self.subTest(name=name):
                converter.calls.clear()
                paths.to_windows("/ucrt64/share/" + name)
                self.assertEqual(converter.calls, [("-w", "/ucrt64/share/" + name)])
        with self.assertRaisesRegex(AssertionError, "unexpected cygpath"):
            paths.to_windows("/ucrt64-other/file")

    def test_owner_table_answers_many_files_with_one_query(self) -> None:
        pacman = stage.Pacman(paths=stage.MsysPaths("/ucrt64", FakeCygpath(self.root)))
        first = write(self.root / "bin/one.dll")
        second = write(self.root / "share/with space.svg")
        foreign = write(self.root / "bin/foreign.dll")
        shared = write(self.root / "bin/shared.dll")
        listing = (
            f"{GLIB} /ucrt64/bin/\n{GLIB} /ucrt64/bin/one.dll\n"
            f"{GCC} /ucrt64/share/with space.svg\nbash /ucrt64/bin/foreign.dll\n"
            f"{GLIB} /ucrt64/bin/shared.dll\n{GCC} /ucrt64/bin/shared.dll\n"
        )
        calls = []

        def fake_run(arguments):
            calls.append(list(arguments))
            out = listing if arguments == ["-Ql"] else f"{GLIB}\n{GCC}\n"
            return subprocess.CompletedProcess([], 0, stdout=out, stderr="")

        pacman._run = fake_run  # type: ignore[assignment]
        self.assertEqual(pacman.owner(first), GLIB)
        self.assertEqual(pacman.owner(second), GCC)
        with self.assertRaisesRegex(stage.StageError, "non-UCRT64"):
            pacman.owner(foreign)
        self.assertEqual(calls, [["-Ql"]])
        with self.assertRaisesRegex(stage.StageError, "ambiguous"):
            pacman.owner(shared)
        self.assertEqual(calls, [["-Ql"], ["-Qoq", "/ucrt64/bin/shared.dll"]])

    def test_installed_file_missing_from_table_is_unowned(self) -> None:
        pacman = stage.Pacman(paths=stage.MsysPaths("/ucrt64", FakeCygpath(self.root)))
        stray = write(self.root / "bin/stray.dll")

        def fake_run(arguments):
            code = 0 if arguments == ["-Ql"] else 1
            return subprocess.CompletedProcess([], code, stdout="", stderr="No package owns it")

        pacman._run = fake_run  # type: ignore[assignment]
        with self.assertRaisesRegex(stage.StageError, "unowned.*No package owns it"):
            pacman.owner(stray)

    def test_real_pacman_owner_query_receives_posix_path(self) -> None:
        converter = FakeCygpath(self.root)
        paths = stage.MsysPaths("/ucrt64", converter)
        pacman = stage.Pacman(paths=paths)
        completed = subprocess.CompletedProcess([], 0, stdout=GLIB + "\n", stderr="")
        with mock.patch.object(pacman, "_run", return_value=completed) as run:
            self.assertEqual(pacman.owner(self.root / "bin/library.dll"), GLIB)
        run.assert_called_once_with(["-Qoq", "/ucrt64/bin/library.dll"])

    def test_cygpath_wrapper_uses_explicit_conversion_modes(self) -> None:
        conversions = [
            subprocess.CompletedProcess([], 0, stdout="D:\\actual\\ucrt64\r\n", stderr=""),
            subprocess.CompletedProcess([], 0, stdout="/ucrt64/bin/library.dll\n", stderr=""),
        ]
        with mock.patch.object(stage.subprocess, "run", side_effect=conversions) as run:
            stage.Cygpath().windows("/ucrt64")
            converted = stage.Cygpath().posix("D:\\actual\\ucrt64\\bin\\library.dll")
        self.assertEqual(converted.as_posix(), "/ucrt64/bin/library.dll")
        self.assertEqual(run.call_args_list[0].args[0][1:], ["-w", "/ucrt64"])
        self.assertEqual(
            run.call_args_list[1].args[0][1:],
            ["-u", "D:\\actual\\ucrt64\\bin\\library.dll"],
        )

    def test_non_code_payload_is_queried_and_unowned_file_fails(self) -> None:
        fake = self.fake_for(legal_files=("share/licenses/glib2/COPYING",))
        write(self.dist / "share/glib-2.0/schemas/org.example.xml")
        with self.assertRaisesRegex(stage.StageError, "unowned"):
            stage.stage_licenses(self.dist, fake, self.root)
        self.assertIn((self.root / "share/glib-2.0/schemas/org.example.xml").as_posix(), fake.owner_queries)

    def test_actual_runtime_layout_and_regenerated_indexes(self) -> None:
        fake = self.fake_for(legal_files=("share/licenses/glib2/COPYING",))
        installed_dll = self.root / "bin/root-dependency.dll"
        write(installed_dll)
        fake.owners[installed_dll.as_posix()] = [GLIB]
        write(self.dist / "root-dependency.dll")
        write(self.dist / stage.APP_ICON_PATH, "project icon\n")
        generated = (
            "lib/gdk-pixbuf-2.0/2.10.0/loaders.cache",
            "share/glib-2.0/schemas/gschemas.compiled",
            "share/icons/Adwaita/icon-theme.cache",
            "share/icons/AdwaitaLegacy/icon-theme.cache",
            "share/icons/hicolor/icon-theme.cache",
        )
        for relative in generated:
            write(self.dist / relative, "generated index\n")

        manifest = stage.stage_licenses(self.dist, fake, self.root)
        files = {entry["path"]: entry for entry in manifest["files"]}
        self.assertEqual(files["root-dependency.dll"]["source_path"], installed_dll.as_posix())
        self.assertEqual(files["root-dependency.dll"]["package"], GLIB)
        self.assertEqual(files[stage.APP_ICON_PATH]["package"], "project")
        for relative in generated:
            self.assertEqual(files[relative]["package"], "project-generated")

    def test_missing_text_stops_release_with_reason(self) -> None:
        # A package shipping no own text whose license has no bundled canonical
        # text (e.g. permissive MIT, which needs its own copyright notice) must
        # still stop the release.
        metadata = package_metadata(package=GLIB, license_metadata="MIT")
        fake = self.fake_for(metadata=metadata)
        with self.assertRaisesRegex(stage.StageError, "not a substitute"):
            stage.stage_licenses(self.dist, fake, self.root)

    def test_empty_text_stops_release(self) -> None:
        fake = self.fake_for()
        empty = write(self.root / "share/licenses/glib2/COPYING", b"")
        fake.files_by_package[GLIB].append(empty)
        with self.assertRaisesRegex(stage.StageError, "empty package-owned"):
            stage.stage_licenses(self.dist, fake, self.root)

    def test_empty_adwaita_assets_keep_ownership_and_hash_records(self) -> None:
        fake = self.fake_for(legal_files=("share/licenses/glib2/COPYING",))
        empty_assets = (
            "share/icons/AdwaitaLegacy/.placeholder",
            "share/icons/AdwaitaLegacy/scalable/.empty",
        )
        for relative in empty_assets:
            installed = self.root / relative
            write(installed, b"")
            write(self.dist / relative, b"")
            fake.owners[installed.as_posix()] = [GLIB]
            fake.files_by_package[GLIB].append(installed)

        manifest = stage.stage_licenses(self.dist, fake, self.root)

        files = {entry["path"]: entry for entry in manifest["files"]}
        for relative in empty_assets:
            self.assertEqual(files[relative]["package"], GLIB)
            self.assertEqual(files[relative]["sha256"], hashlib.sha256(b"").hexdigest())
            self.assertEqual(files[relative]["source_path"], (self.root / relative).as_posix())

    def test_gcc_runtime_requires_both_texts(self) -> None:
        metadata = package_metadata(
            package=GCC,
            base="mingw-w64-gcc",
            license_metadata="GPL-3.0-or-later WITH GCC-exception-3.1",
        )
        fake = self.fake_for(package=GCC, metadata=metadata, legal_files=("share/licenses/libstdc++/COPYING3",))
        with self.assertRaisesRegex(stage.StageError, "COPYING.RUNTIME"):
            stage.stage_licenses(self.dist, fake, self.root)

    def test_libquadmath_requires_copying_lib_not_gcc_pair(self) -> None:
        metadata = package_metadata(
            package=QUADMATH,
            base="mingw-w64-gcc",
            license_metadata="LGPL-2.1-or-later",
        )
        fake = self.fake_for(
            package=QUADMATH,
            metadata=metadata,
            legal_files=("share/licenses/libquadmath/COPYING.LIB",),
        )

        manifest = stage.stage_licenses(self.dist, fake, self.root)

        license_files = manifest["packages"][0]["license_files"]
        self.assertEqual(len(license_files), 1)
        self.assertTrue(license_files[0]["path"].endswith("/COPYING.LIB"))
        self.assertEqual(
            stage.special_license_requirements(QUADMATH, "mingw-w64-gcc")[0],
            ("COPYING.LIB",),
        )
        self.assertEqual(
            stage.special_license_requirements(
                "mingw-w64-ucrt-x86_64-winpthreads", "mingw-w64-winpthreads"
            )[0],
            ("COPYING",),
        )

    def test_permissive_only_package_needs_no_source(self) -> None:
        self.assertFalse(stage.requires_corresponding_source("MIT AND BSD-3-Clause"))
        self.assertTrue(stage.requires_corresponding_source("custom:unclear"))
        self.assertTrue(stage.requires_corresponding_source("AGPL-3.0-only"))
        self.assertTrue(stage.requires_corresponding_source(""))

    def test_pkgbase_from_desc_reads_base_section(self) -> None:
        self.assertEqual(
            stage.pkgbase_from_desc(
                "%NAME%\nmingw-w64-ucrt-x86_64-gettext-runtime\n\n"
                "%BASE%\nmingw-w64-gettext\n\n%DESC%\ntext\n"
            ),
            "mingw-w64-gettext",
        )

    def test_pkgbase_from_desc_absent_or_empty(self) -> None:
        self.assertEqual(stage.pkgbase_from_desc("%NAME%\npackage\n"), "")
        self.assertEqual(stage.pkgbase_from_desc("%BASE%\n\nmingw-w64-x\n"), "")

    def test_pacman_info_retains_raw_license_spelling(self) -> None:
        info = stage.parse_pacman_info(
            "Name            : package\n"
            "Version         : 1-2\n"
            "Package Base    : base\n"
            "URL             : https://example.invalid\n"
            "Licenses        : custom:MyLicense  BSD3\n"
            "                  GPL2\n"
        )
        self.assertEqual(info["Licenses"], "custom:MyLicense  BSD3 GPL2")
        self.assertEqual(info["Package Base"], "base")


class PacmanMetadataTests(unittest.TestCase):
    def _pacman(self, qi_output: str, desc: str = "") -> "stage.Pacman":
        pacman = stage.Pacman()

        def fake_run_exe(executable, arguments):
            args = list(arguments)
            if executable == "pacman" and args[0] == "-Q" and len(args) == 2:
                out = "%s 51.0-1\n" % args[1]
            elif executable == "pacman" and args[0] == "-Qi":
                out = qi_output
            elif executable == "pacman-conf":
                out = "/var/lib/pacman/\n"
            elif executable == "cat":
                # Absent desc text models a local database read that fails.
                return subprocess.CompletedProcess(
                    args, 0 if desc else 1, stdout=desc, stderr=""
                )
            else:
                out = ""
            return subprocess.CompletedProcess(args, 0, stdout=out, stderr="")

        pacman._run_exe = fake_run_exe  # type: ignore[assignment]
        return pacman

    QI_WITH_BASE = (
        "Name            : mingw-w64-ucrt-x86_64-glib2\n"
        "Version         : 51.0-1\n"
        "Package Base    : mingw-w64-glib2\n"
        "Licenses        : LGPL-2.1-or-later\n"
    )
    QI_NO_BASE = (
        "Name            : mingw-w64-ucrt-x86_64-adwaita-icon-theme\n"
        "Version         : 51.0-1\n"
        "Licenses        : LGPL-3.0-or-later\n"
    )
    QI_SPLIT_NO_BASE = (
        "Name            : mingw-w64-ucrt-x86_64-gettext-runtime\n"
        "Version         : 51.0-1\n"
        "Licenses        : GPL-3.0-or-later AND LGPL-2.1-or-later\n"
    )
    DESC_SPLIT_BASE = (
        "%NAME%\n"
        "mingw-w64-ucrt-x86_64-gettext-runtime\n"
        "\n"
        "%VERSION%\n"
        "51.0-1\n"
        "\n"
        "%BASE%\n"
        "mingw-w64-gettext\n"
        "\n"
        "%DESC%\n"
        "GNU internationalization runtime library\n"
    )

    def test_uses_reported_package_base(self) -> None:
        meta = self._pacman(self.QI_WITH_BASE).metadata(
            "mingw-w64-ucrt-x86_64-glib2"
        )
        self.assertEqual(meta["base"], "mingw-w64-glib2")

    def test_reads_split_package_base_from_local_database(self) -> None:
        # pacman -Qi omits the base; a split package's name cannot be reduced to
        # its base, so the local database %BASE% is authoritative.
        meta = self._pacman(self.QI_SPLIT_NO_BASE, desc=self.DESC_SPLIT_BASE).metadata(
            "mingw-w64-ucrt-x86_64-gettext-runtime"
        )
        self.assertEqual(meta["base"], "mingw-w64-gettext")

    def test_derives_base_when_database_also_lacks_base(self) -> None:
        # If the local database cannot be read either, fall back to the UCRT64
        # naming convention (correct for non-split packages).
        meta = self._pacman(self.QI_NO_BASE).metadata(
            "mingw-w64-ucrt-x86_64-adwaita-icon-theme"
        )
        self.assertEqual(meta["base"], "mingw-w64-adwaita-icon-theme")


class CanonicalLicenseTests(unittest.TestCase):
    def test_resolves_common_copyleft_to_bundled_text(self) -> None:
        resolved = stage.canonical_license_texts("LGPL-2.1-or-later")
        self.assertEqual([name for _, name in resolved], ["LGPL-2.1-or-later.txt"])
        self.assertTrue(resolved[0][0].is_file())

    def test_strips_spdx_prefix(self) -> None:
        resolved = stage.canonical_license_texts("spdx:LGPL-2.1-or-later")
        self.assertEqual([name for _, name in resolved], ["LGPL-2.1-or-later.txt"])

    def test_only_and_or_later_share_one_family_text(self) -> None:
        only = stage.canonical_license_texts("GPL-3.0-only")
        later = stage.canonical_license_texts("GPL-3.0-or-later")
        self.assertEqual(only[0][0], later[0][0])

    def test_permissive_and_custom_have_no_canonical_text(self) -> None:
        self.assertEqual(stage.canonical_license_texts("MIT"), [])
        self.assertEqual(stage.canonical_license_texts("custom:whatever"), [])

    def test_empty_or_none_metadata(self) -> None:
        self.assertEqual(stage.canonical_license_texts(""), [])
        self.assertEqual(stage.canonical_license_texts("None"), [])

    def test_expression_requires_every_license_bundled(self) -> None:
        self.assertEqual(stage.canonical_license_texts("LGPL-2.1-or-later OR MIT"), [])
        both = stage.canonical_license_texts("LGPL-2.1-or-later OR MPL-2.0")
        self.assertEqual(
            sorted(name for _, name in both),
            ["LGPL-2.1-or-later.txt", "MPL-2.0.txt"],
        )


class SourceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.dist = self.base / "dist-win"
        self.output = self.base / "dist-sources"
        self.dist.mkdir()
        self.manifest = {
            "schema_version": stage.SCHEMA_VERSION,
            "environment": {"name": "UCRT64"},
            "packages": [
                {
                    "name": GLIB,
                    "version": "2.80.0-1",
                    "base": "mingw-w64-glib2",
                    "license_metadata": "LGPL-2.1-or-later",
                    "homepage": "https://example.invalid",
                    "license_files": [],
                    "corresponding_source": {
                        "required": True,
                        "status": "pending",
                        "package_base": "mingw-w64-glib2",
                        "version": "2.80.0-1",
                        "candidates": stage.source_archive_candidates("mingw-w64-glib2", "2.80.0-1"),
                    },
                }
            ],
            "files": [],
        }
        self.manifest_path = self.dist.joinpath(*stage.MANIFEST_PATH.parts)
        self.save_manifest()

    def save_manifest(self) -> None:
        self.manifest_path.parent.mkdir(parents=True, exist_ok=True)
        self.manifest_path.write_text(json.dumps(self.manifest), encoding="utf-8")

    def load_manifest(self):
        return json.loads(self.manifest_path.read_text(encoding="utf-8"))

    def signature_verifier(self, archive: Path, signature: Path) -> None:
        if signature.read_bytes() != SIGNATURE:
            raise fetch.SourceError("fake signature verification failed")

    def srcinfo_reader(self, archive: Path) -> str:
        return SRCINFO

    def run_fetch(self, downloader, signature_verifier=None, srcinfo_reader=None):
        return fetch.fetch_corresponding_sources(
            self.dist,
            self.output,
            downloader,
            signature_verifier=signature_verifier or self.signature_verifier,
            srcinfo_reader=srcinfo_reader or self.srcinfo_reader,
        )

    @staticmethod
    def successful_download(url: str, destination: Path, archive_content=ZSTD_SOURCE) -> None:
        write(destination, SIGNATURE if url.endswith(".sig") else archive_content)

    def test_exact_url_hash_and_separate_release_assets(self) -> None:
        calls = []

        def downloader(url: str, destination: Path) -> None:
            calls.append(url)
            self.successful_download(url, destination)

        result = self.run_fetch(downloader)
        expected_url = "https://repo.msys2.org/mingw/sources/mingw-w64-glib2-2.80.0-1.src.tar.zst"
        expected_hash = hashlib.sha256(ZSTD_SOURCE).hexdigest()
        self.assertEqual(calls, [expected_url, expected_url + ".sig"])
        archive = self.output / "mingw-w64-glib2-2.80.0-1.src.tar.zst"
        self.assertTrue(archive.is_file())
        self.assertTrue(archive.with_name(archive.name + ".sig").is_file())
        self.assertFalse(archive.is_relative_to(self.dist))
        source = result["packages"][0]["corresponding_source"]
        self.assertEqual(source["url"], expected_url)
        self.assertEqual(source["sha256"], expected_hash)
        self.assertEqual(source["signature_url"], expected_url + ".sig")
        self.assertEqual(source["signature_sha256"], hashlib.sha256(SIGNATURE).hexdigest())
        self.assertEqual(source["status"], "available")
        self.assertEqual((self.output / "SHA256SUMS").read_text(encoding="utf-8"), "%s  %s\n" % (expected_hash, archive.name))
        corresponding = self.dist.joinpath(*stage.CORRESPONDING_SOURCE_PATH.parts).read_text(encoding="utf-8")
        self.assertIn(expected_url, corresponding)
        self.assertIn(expected_hash, corresponding)
        self.assertIn("mingw-w64-glib2", corresponding)
        self.assertIn("2.80.0-1", corresponding)
        self.assertIn("separate release assets", corresponding)
        notices_path = self.dist.joinpath(*stage.MSYS2_NOTICES_PATH.parts)
        self.assertIn("Corresponding source status: available", notices_path.read_text(encoding="utf-8"))
        notice_record = next(entry for entry in result["files"] if entry["path"] == stage.MSYS2_NOTICES_PATH.as_posix())
        self.assertEqual(notice_record["sha256"], hashlib.sha256(notices_path.read_bytes()).hexdigest())
        readme = (self.output / "README-SOURCES.txt").read_text(encoding="utf-8")
        self.assertIn("source-only", readme)
        self.assertIn("alongside", readme)
        self.assertIn("must not be packed inside", readme)

        def no_network(url: str, destination: Path) -> None:
            raise AssertionError("a verified source archive must be reused without network access")

        rerun = self.run_fetch(no_network)
        self.assertEqual(rerun["packages"][0]["corresponding_source"], source)
        self.assertEqual(rerun["files"], result["files"])

    def test_fallback_to_exact_xz_archive(self) -> None:
        calls = []

        def downloader(url: str, destination: Path) -> None:
            calls.append(url)
            if url.endswith(".src.tar.zst"):
                raise fetch.SourceDownloadError("404")
            self.successful_download(url, destination, XZ_SOURCE)

        result = self.run_fetch(downloader)
        self.assertEqual(len(calls), 3)
        self.assertTrue(calls[0].endswith(".src.tar.zst"))
        self.assertTrue(calls[1].endswith(".src.tar.xz"))
        self.assertTrue(calls[2].endswith(".src.tar.xz.sig"))
        source = result["packages"][0]["corresponding_source"]
        self.assertTrue(source["url"].endswith(".src.tar.xz"))
        self.assertEqual(source["sha256"], hashlib.sha256(XZ_SOURCE).hexdigest())

    def test_missing_archive_stops_release(self) -> None:
        def downloader(url: str, destination: Path) -> None:
            raise fetch.SourceDownloadError("404 for %s" % url)

        with self.assertRaisesRegex(fetch.SourceError, "no downloadable/verifiable.*404"):
            self.run_fetch(downloader)
        self.assertEqual(self.load_manifest()["packages"][0]["corresponding_source"]["status"], "pending")

    def test_existing_hash_mismatch_stops_without_network(self) -> None:
        expected_url = self.manifest["packages"][0]["corresponding_source"]["candidates"][0]
        archive_name = "mingw-w64-glib2-2.80.0-1.src.tar.zst"
        write(self.output / archive_name, b"\x28\xb5\x2f\xfdcorrupt\n")
        source = self.manifest["packages"][0]["corresponding_source"]
        source["candidates"] = [expected_url]
        source["sha256"] = hashlib.sha256(ZSTD_SOURCE).hexdigest()
        self.save_manifest()

        def downloader(url: str, destination: Path) -> None:
            raise AssertionError("network must not be used for an existing pinned archive")

        with self.assertRaisesRegex(fetch.SourceError, "SHA256 mismatch"):
            self.run_fetch(downloader)

    def test_missing_signature_is_fatal_without_format_fallback(self) -> None:
        calls = []

        def downloader(url: str, destination: Path) -> None:
            calls.append(url)
            if url.endswith(".sig"):
                raise fetch.SourceDownloadError("404 signature")
            self.successful_download(url, destination)

        with self.assertRaisesRegex(fetch.SourceError, "required source signature download failed.*404"):
            self.run_fetch(downloader)
        expected_url = self.manifest["packages"][0]["corresponding_source"]["candidates"][0]
        self.assertEqual(calls, [expected_url, expected_url + ".sig"])
        self.assertEqual(self.load_manifest()["packages"][0]["corresponding_source"]["status"], "pending")
        self.assertFalse(any(self.output.glob("*.src.tar.*")))

    def test_invalid_signature_is_fatal_without_format_fallback(self) -> None:
        calls = []

        def downloader(url: str, destination: Path) -> None:
            calls.append(url)
            self.successful_download(url, destination)

        def reject_signature(archive: Path, signature: Path) -> None:
            raise fetch.SourceError("invalid MSYS2 signature")

        with self.assertRaisesRegex(fetch.SourceError, "invalid MSYS2 signature"):
            self.run_fetch(downloader, signature_verifier=reject_signature)
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.load_manifest()["packages"][0]["corresponding_source"]["status"], "pending")
        self.assertFalse(any(self.output.glob("*.src.tar.*")))

    def test_srcinfo_identity_mismatch_stops_before_archive_is_available(self) -> None:
        def downloader(url: str, destination: Path) -> None:
            self.successful_download(url, destination)

        def wrong_srcinfo(archive: Path) -> str:
            return "pkgbase = mingw-w64-glib2\npkgver = 2.80.0\npkgrel = 2\n"

        with self.assertRaisesRegex(fetch.SourceError, r"\.SRCINFO version mismatch.*2\.80\.0-1.*2\.80\.0-2"):
            self.run_fetch(downloader, srcinfo_reader=wrong_srcinfo)
        self.assertEqual(self.load_manifest()["packages"][0]["corresponding_source"]["status"], "pending")
        self.assertFalse(any(self.output.glob("*.src.tar.*")))
        self.assertFalse(any(self.output.glob("*.part")))

    def test_srcinfo_validation_includes_epoch_pkgver_and_pkgrel(self) -> None:
        content = "pkgbase = base\nepoch = 2\npkgver = 3.4\npkgrel = 5\n"
        self.assertEqual(
            fetch.validate_srcinfo(content, "base", "2:3.4-5"),
            {"pkgbase": "base", "version": "2:3.4-5"},
        )
        with self.assertRaisesRegex(fetch.SourceError, "pkgbase mismatch"):
            fetch.validate_srcinfo(content, "other", "2:3.4-5")
        with self.assertRaisesRegex(fetch.SourceError, "version mismatch"):
            fetch.validate_srcinfo(content, "base", "3.4-5")
        with self.assertRaisesRegex(fetch.SourceError, "pkgrel"):
            fetch.validate_srcinfo("pkgbase = base\npkgver = 3.4\n", "base", "3.4-5")

    def test_existing_pinned_archive_still_requires_signature(self) -> None:
        url = self.manifest["packages"][0]["corresponding_source"]["candidates"][0]
        archive_name = "mingw-w64-glib2-2.80.0-1.src.tar.zst"
        write(self.output / archive_name, ZSTD_SOURCE)
        source = self.manifest["packages"][0]["corresponding_source"]
        source["candidates"] = [url]
        source["sha256"] = hashlib.sha256(ZSTD_SOURCE).hexdigest()
        self.save_manifest()

        def no_network(url: str, destination: Path) -> None:
            raise AssertionError("an existing pinned archive must not trigger network access")

        with self.assertRaisesRegex(fetch.SourceError, "required source signature is missing"):
            self.run_fetch(no_network)

    def test_gpg_dearmors_keyring_then_verifies_and_fails_closed(self) -> None:
        # The keyring is an MSYS path the function must never read with native
        # Python; only gpg touches it, so no keyring file need exist here.
        archive = write(self.output / "archive.src.tar.zst", ZSTD_SOURCE)
        signature = write(self.output / "archive.src.tar.zst.sig", SIGNATURE)
        ok = subprocess.CompletedProcess([], 0, stdout=b"", stderr=b"")
        with mock.patch.object(fetch.subprocess, "run", side_effect=[ok, ok]) as run:
            fetch.verify_archive_signature(archive, signature)
        self.assertEqual(run.call_count, 2)
        dearmor_call = run.call_args_list[0]
        verify_call = run.call_args_list[1]
        dearmor_cmd = dearmor_call.args[0]
        verify_cmd = verify_call.args[0]
        self.assertIn("--dearmor", dearmor_cmd)
        self.assertEqual(dearmor_cmd[-1], fetch.DEFAULT_KEYRING)
        # gpg runs inside the temp dir and names the keyring relatively so an
        # absolute Windows path is never handed to --keyring.
        self.assertEqual(dearmor_cmd[dearmor_cmd.index("--output") + 1], "./msys2-keyring.gpg")
        self.assertIsNotNone(dearmor_call.kwargs.get("cwd"))
        self.assertEqual(
            verify_cmd[1:5], ["--batch", "--no-tty", "--no-default-keyring", "--keyring"]
        )
        self.assertEqual(verify_cmd[5], "./msys2-keyring.gpg")
        self.assertIsNotNone(verify_call.kwargs.get("cwd"))
        self.assertIn("--trust-model", verify_cmd)
        self.assertIn("always", verify_cmd)
        # gpg runs in the temp dir, so the operands must be absolute, not the
        # caller's CWD-relative paths.
        self.assertEqual(
            verify_cmd[-3:],
            ["--verify", os.path.abspath(str(signature)), os.path.abspath(str(archive))],
        )

        failure = subprocess.CompletedProcess([], 2, stdout=b"", stderr=b"keyring unavailable")
        with mock.patch.object(fetch.subprocess, "run", side_effect=[ok, failure]):
            with self.assertRaisesRegex(fetch.SourceError, "keyring.*unavailable"):
                fetch.verify_archive_signature(archive, signature)

    def test_gpg_falls_back_to_keyring_directly_when_dearmor_fails(self) -> None:
        archive = write(self.output / "archive.src.tar.zst", ZSTD_SOURCE)
        signature = write(self.output / "archive.src.tar.zst.sig", SIGNATURE)
        dearmor_fail = subprocess.CompletedProcess([], 2, stdout=b"", stderr=b"no valid OpenPGP data")
        verify_ok = subprocess.CompletedProcess([], 0, stdout=b"", stderr=b"")
        with mock.patch.object(
            fetch.subprocess, "run", side_effect=[dearmor_fail, verify_ok]
        ) as run:
            fetch.verify_archive_signature(
                archive, signature, keyring="/usr/share/pacman/keyrings/binary.gpg"
            )
        verify_cmd = run.call_args_list[1].args[0]
        # An already-binary keyring (dearmor fails) is used directly.
        self.assertEqual(verify_cmd[5], "/usr/share/pacman/keyrings/binary.gpg")
        self.assertEqual(
            verify_cmd[-3:],
            ["--verify", os.path.abspath(str(signature)), os.path.abspath(str(archive))],
        )

    def test_system_tar_extracts_exactly_one_srcinfo(self) -> None:
        archive = write(self.output / "archive.src.tar.zst", ZSTD_SOURCE)
        listing = subprocess.CompletedProcess(
            [], 0, stdout=b"base/.SRCINFO\nbase/PKGBUILD\n", stderr=b""
        )
        extracted = subprocess.CompletedProcess([], 0, stdout=SRCINFO.encode(), stderr=b"")
        with mock.patch.object(fetch.subprocess, "run", side_effect=[listing, extracted]) as run:
            self.assertEqual(fetch.extract_srcinfo(archive), SRCINFO)
        self.assertEqual(run.call_args_list[0].args[0][1:], ["-tf", str(archive)])
        self.assertEqual(
            run.call_args_list[1].args[0][1:],
            ["-xOf", str(archive), "--", "base/.SRCINFO"],
        )

        duplicate = subprocess.CompletedProcess(
            [], 0, stdout=b"one/.SRCINFO\ntwo/.SRCINFO\n", stderr=b""
        )
        with mock.patch.object(fetch.subprocess, "run", return_value=duplicate):
            with self.assertRaisesRegex(fetch.SourceError, "exactly one .SRCINFO"):
                fetch.extract_srcinfo(archive)

    def test_output_cannot_be_inside_application(self) -> None:
        with self.assertRaisesRegex(fetch.SourceError, "must not be inside"):
            fetch.fetch_corresponding_sources(
                self.dist,
                self.dist / "sources",
                lambda url, path: None,
                signature_verifier=self.signature_verifier,
                srcinfo_reader=self.srcinfo_reader,
            )


if __name__ == "__main__":
    unittest.main()
