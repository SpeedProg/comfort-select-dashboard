#!/usr/bin/env python3
"""Platform-independent tests for the Windows runtime packager."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from package_windows import (  # noqa: E402
    Dependency,
    PackagingError,
    check_duplicate_basenames,
    is_allowed_runtime_dll,
    is_api_contract,
    is_windows_system_path,
    parse_ntldd_output,
    relativize_loader_paths,
    runtime_dependency_paths,
    validate_loaders_cache,
    windows_system_dll_exists,
)


class NtlddParsingTest(unittest.TestCase):
    def test_recursive_delay_load_and_unresolved_lines(self) -> None:
        output = (
            "C:\\dist\\comfort_select_dashboard.exe (0x00000001)\n"
            "\tlibgtk-4-1.dll => C:\\msys64\\ucrt64\\bin\\libgtk-4-1.dll "
            "(0x00007FF812340000)\n"
            "\t\tlibdelay.DLL => C:\\Conan Packages\\abc\\bin\\libdelay.DLL\n"
            "\tlibmissing.dll => not found\n"
            "\tapi-ms-win-core-file-l1-1-0.dll => not found\n"
            "KERNEL32.dll => C:\\WINDOWS\\System32\\KERNEL32.DLL (0x0)\n"
            "this header is not a dependency\n"
        )

        self.assertEqual(
            parse_ntldd_output(output),
            [
                Dependency(
                    "libgtk-4-1.dll",
                    "C:\\msys64\\ucrt64\\bin\\libgtk-4-1.dll",
                ),
                Dependency(
                    "libdelay.DLL",
                    "C:\\Conan Packages\\abc\\bin\\libdelay.DLL",
                ),
                Dependency("libmissing.dll", None),
                Dependency("api-ms-win-core-file-l1-1-0.dll", None),
                Dependency("KERNEL32.dll", "C:\\WINDOWS\\System32\\KERNEL32.DLL"),
            ],
        )

    def test_not_found_is_case_insensitive_and_root_is_ignored(self) -> None:
        self.assertEqual(
            parse_ntldd_output(
                "program.exe (0x1234)\n  foo.dll => NOT FOUND\n"
            ),
            [Dependency("foo.dll", None)],
        )


class PathFilteringTest(unittest.TestCase):
    def setUp(self) -> None:
        self.prefix = r"C:\msys64\ucrt64"
        self.conan = r"C:\Users\runner\.conan2\p\abc\p\bin"
        self.roots = [self.prefix, self.conan]

    def test_only_dlls_below_approved_roots_are_allowed(self) -> None:
        self.assertTrue(
            is_allowed_runtime_dll(
                self.prefix + r"\bin\LIBGTK-4-1.DLL", self.roots
            )
        )
        self.assertTrue(
            is_allowed_runtime_dll(self.conan + r"\fmt.dll", self.roots)
        )
        self.assertFalse(
            is_allowed_runtime_dll(r"D:\untrusted\libgtk-4-1.dll", self.roots)
        )
        self.assertFalse(
            is_allowed_runtime_dll(self.prefix + r"\lib\foo.dll.a", self.roots)
        )
        self.assertFalse(
            is_allowed_runtime_dll(self.prefix + r"\lib\libfoo.a", self.roots)
        )

    def test_windows_directories_and_api_contracts(self) -> None:
        self.assertTrue(
            is_windows_system_path(r"c:\windows\SYSTEM32\Kernel32.dll")
        )
        self.assertTrue(
            is_windows_system_path(r"C:\WINDOWS\WinSxS\abc\ucrtbase.dll")
        )
        self.assertFalse(
            is_windows_system_path(r"C:\msys64\ucrt64\bin\Kernel32.dll")
        )
        self.assertTrue(is_api_contract("API-MS-WIN-CORE-FOO-L1-1-0.DLL"))
        self.assertTrue(is_api_contract("ext-ms-win-foo.dll"))
        self.assertFalse(is_api_contract("libapi-client.dll"))

    def test_system_and_contract_dependencies_are_not_staged(self) -> None:
        dependencies = [
            Dependency("libgtk.dll", self.prefix + r"\bin\libgtk.dll"),
            Dependency("KERNEL32.dll", r"C:\Windows\System32\KERNEL32.DLL"),
            Dependency("ntdll.dll", None),
            Dependency("api-ms-win-core-foo.dll", None),
        ]
        self.assertEqual(
            runtime_dependency_paths(dependencies, self.roots),
            [self.prefix + r"\bin\libgtk.dll"],
        )

    def test_unresolved_non_system_import_fails(self) -> None:
        with self.assertRaisesRegex(PackagingError, "libmissing.dll"):
            runtime_dependency_paths(
                [Dependency("libmissing.dll", None)], self.roots
            )

    def test_windows_attestation_and_data_protection_dlls_are_ignored(self) -> None:
        dependencies = [
            Dependency("wtdccm.dll", None),
            Dependency("PdmUtilities.dll", None),
            Dependency("HvsiFileTrust.dll", None),
            Dependency("WTDSENSOR.dll", None),
            Dependency("wpaxholder.dll", None),
            Dependency("AzureAttestManager.dll", None),
            Dependency("AzureAttestNormal.dll", None),
        ]
        self.assertEqual(runtime_dependency_paths(dependencies, self.roots), [])

    def test_unresolved_dll_present_in_system_directory_is_ignored(self) -> None:
        present = {"newos.dll"}
        self.assertEqual(
            runtime_dependency_paths(
                [Dependency("NewOS.dll", None)],
                self.roots,
                system_dll_present=lambda name: name.casefold() in present,
            ),
            [],
        )

    def test_unresolved_dll_absent_from_system_directory_still_fails(self) -> None:
        with self.assertRaisesRegex(PackagingError, "libmissing.dll"):
            runtime_dependency_paths(
                [Dependency("libmissing.dll", None)],
                self.roots,
                system_dll_present=lambda name: False,
            )

    def test_unresolved_names_are_deduplicated_case_insensitively(self) -> None:
        with self.assertRaises(PackagingError) as context:
            runtime_dependency_paths(
                [
                    Dependency("libmissing.dll", None),
                    Dependency("LibMissing.dll", None),
                    Dependency("libmissing.dll", None),
                ],
                self.roots,
            )
        self.assertEqual(str(context.exception).count("libmissing.dll"), 1)

    def test_staged_copy_is_preferred_over_build_tree_duplicate(self) -> None:
        dist = r"C:\dist"
        staged = dist + r"\libgio-2.0-0.dll"
        original = self.prefix + r"\bin\libgio-2.0-0.dll"
        # The final validation scan reports the same DLL inside dist (the staged
        # copy) and at its build-tree origin; the staged copy must win whatever
        # order ntldd lists them in.
        for order in ([staged, original], [original, staged]):
            with self.subTest(order=order):
                self.assertEqual(
                    runtime_dependency_paths(
                        [Dependency("libgio-2.0-0.dll", path) for path in order],
                        [dist],
                    ),
                    [staged],
                )

    def test_dependency_present_in_dist_is_accepted_despite_outside_resolution(
        self,
    ) -> None:
        # Final validation: ntldd resolves a gdk-pixbuf loader's private chain
        # to MINGW_PREFIX, but a copy is already staged in dist, so the package
        # is self-contained and must pass.
        self.assertEqual(
            runtime_dependency_paths(
                [Dependency("librsvg-2-2.dll", self.prefix + r"\bin\librsvg-2-2.dll")],
                [r"C:\dist"],
                allowed_basenames=frozenset({"librsvg-2-2.dll"}),
            ),
            [],
        )

    def test_dependency_absent_from_dist_is_still_rejected(self) -> None:
        with self.assertRaisesRegex(PackagingError, "outside"):
            runtime_dependency_paths(
                [Dependency("libxml2-16.dll", self.prefix + r"\bin\libxml2-16.dll")],
                [r"C:\dist"],
                allowed_basenames=frozenset({"librsvg-2-2.dll"}),
            )

    def test_outside_and_import_library_paths_fail(self) -> None:
        for path in (r"D:\other\foo.dll", self.prefix + r"\lib\foo.dll.a"):
            with self.subTest(path=path):
                with self.assertRaisesRegex(PackagingError, "outside"):
                    runtime_dependency_paths(
                        [Dependency("foo.dll", path)], self.roots
                    )

    def test_non_native_msys_runtime_always_fails(self) -> None:
        with self.assertRaisesRegex(PackagingError, "non-native MSYS"):
            runtime_dependency_paths(
                [
                    Dependency(
                        "msys-2.0.dll", self.prefix + r"\bin\msys-2.0.dll"
                    )
                ],
                self.roots,
            )

    def test_final_external_resolution_is_rejected(self) -> None:
        with self.assertRaisesRegex(PackagingError, "outside"):
            runtime_dependency_paths(
                [Dependency("foo.dll", self.prefix + r"\bin\foo.dll")],
                [r"C:\dist"],
            )


class WindowsSystemDllExistenceTest(unittest.TestCase):
    def test_file_in_system32_is_recognized_case_insensitively(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            system32 = Path(tmp) / "System32"
            system32.mkdir()
            (system32 / "wtdccm.dll").write_bytes(b"")
            self.assertTrue(windows_system_dll_exists("WTDCCM.DLL", tmp))
            self.assertTrue(windows_system_dll_exists("wtdccm.dll", tmp))
            self.assertFalse(windows_system_dll_exists("absent.dll", tmp))

    def test_syswow64_is_also_searched(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            syswow64 = Path(tmp) / "SysWOW64"
            syswow64.mkdir()
            (syswow64 / "AzureAttestManager.dll").write_bytes(b"")
            self.assertTrue(windows_system_dll_exists("azureattestmanager.dll", tmp))

    def test_non_dll_and_missing_root_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            system32 = Path(tmp) / "System32"
            system32.mkdir()
            (system32 / "foo.exe").write_bytes(b"")
            self.assertFalse(windows_system_dll_exists("foo.exe", tmp))
        self.assertFalse(
            windows_system_dll_exists("anything.dll", str(Path(tmp) / "gone"))
        )


class DuplicateBasenameTest(unittest.TestCase):
    def test_same_path_with_windows_case_and_slashes_is_not_duplicate(self) -> None:
        check_duplicate_basenames(
            [
                r"C:\msys64\ucrt64\bin\Foo.dll",
                "c:/msys64/ucrt64/bin/foo.DLL",
            ]
        )

    def test_different_paths_with_same_basename_fail(self) -> None:
        with self.assertRaisesRegex(PackagingError, "foo.dll"):
            check_duplicate_basenames(
                [r"C:\one\Foo.dll", r"C:\two\foo.DLL"]
            )

    def test_dependency_validation_checks_duplicates(self) -> None:
        roots = [r"C:\one", r"C:\two"]
        with self.assertRaisesRegex(PackagingError, "duplicate DLL basename"):
            runtime_dependency_paths(
                [
                    Dependency("Foo.dll", r"C:\one\Foo.dll"),
                    Dependency("foo.dll", r"C:\two\foo.dll"),
                ],
                roots,
            )


class LoadersCacheValidationTest(unittest.TestCase):
    VALID_CACHE = """# GdkPixbuf Image Loader Modules file
\"lib/gdk-pixbuf-2.0/2.10.0/loaders/pixbufloader_png.dll\"
\"png\" 5 \"gdk-pixbuf\" \"PNG\" \"LGPL\"
\"lib/gdk-pixbuf-2.0/2.10.0/loaders/pixbufloader_svg.dll\"
\"svg\" 5 \"gdk-pixbuf\" \"SVG\" \"LGPL\"
"""

    def test_relative_cache_with_svg_is_valid(self) -> None:
        validate_loaders_cache(self.VALID_CACHE)

    def test_absolute_drive_path_fails(self) -> None:
        cache = self.VALID_CACHE.replace(
            '"lib/gdk-pixbuf-2.0/2.10.0/loaders/pixbufloader_svg.dll"',
            r'"C:\msys64\ucrt64\lib\gdk-pixbuf-2.0\2.10.0\loaders\pixbufloader_svg.dll"',
        )
        with self.assertRaisesRegex(PackagingError, "absolute Windows path"):
            validate_loaders_cache(cache)

    def test_unc_and_posix_absolute_paths_fail(self) -> None:
        cases = [
            r'"\\server\share\pixbufloader_svg.dll"',
            '"/ucrt64/lib/gdk-pixbuf-2.0/2.10.0/loaders/pixbufloader_svg.dll"',
        ]
        for absolute in cases:
            with self.subTest(absolute=absolute):
                cache = self.VALID_CACHE.replace(
                    '"lib/gdk-pixbuf-2.0/2.10.0/loaders/pixbufloader_svg.dll"',
                    absolute,
                )
                with self.assertRaisesRegex(PackagingError, "absolute"):
                    validate_loaders_cache(cache)

    def test_missing_svg_loader_fails(self) -> None:
        cache = self.VALID_CACHE.replace("pixbufloader_svg", "pixbufloader_png")
        with self.assertRaisesRegex(PackagingError, "pixbufloader_svg"):
            validate_loaders_cache(cache)

    def test_loader_signature_resembling_a_path_is_accepted(self) -> None:
        # The XPM loader's magic signature begins with "/" and its mask with a
        # backslash; neither is a module path and both must pass validation.
        cache = self.VALID_CACHE + (
            '"/* XPM */" "" 100\n'
            '"/*" "" 50\n'
            '"MM\\\\*" "" 100\n'
        )
        validate_loaders_cache(cache)


class RelativizeLoaderPathsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.dist = Path(r"C:\dist")
        self.loaders = [
            self.dist / "lib" / "gdk-pixbuf-2.0" / "2.10.0" / "loaders" / name
            for name in ("pixbufloader_png.dll", "pixbufloader_svg.dll")
        ]

    def _cache(self, png_path: str, svg_path: str) -> str:
        return (
            "# GdkPixbuf Image Loader Modules file\n"
            "# Automatically generated file, do not edit\n"
            "#\n"
            f'"{png_path}"\n'
            '"png" 5 "gdk-pixbuf" "PNG" "LGPL"\n'
            '"image/png" ""\n'
            '"png" ""\n'
            "\n"
            f'"{svg_path}"\n'
            '"svg" 5 "gdk-pixbuf" "SVG" "LGPL"\n'
            '"image/svg+xml" ""\n'
            '"svg" "svgz" ""\n'
            "\n"
        )

    def test_absolute_posix_paths_become_dist_relative(self) -> None:
        cache = self._cache(
            "/d/a/dist/lib/gdk-pixbuf-2.0/2.10.0/loaders/pixbufloader_png.dll",
            "/d/a/dist/lib/gdk-pixbuf-2.0/2.10.0/loaders/pixbufloader_svg.dll",
        )
        result = relativize_loader_paths(cache, self.loaders, self.dist)
        self.assertIn(
            '"lib/gdk-pixbuf-2.0/2.10.0/loaders/pixbufloader_svg.dll"', result
        )
        self.assertNotIn("/d/a/dist", result)
        # Attribute lines and comments are preserved verbatim.
        self.assertIn('"png" 5 "gdk-pixbuf" "PNG" "LGPL"', result)
        self.assertIn("# GdkPixbuf Image Loader Modules file", result)
        validate_loaders_cache(result)

    def test_absolute_windows_and_escaped_backslash_paths(self) -> None:
        cache = self._cache(
            r"D:/dist/lib/gdk-pixbuf-2.0/2.10.0/loaders/pixbufloader_png.dll",
            r"C:\\dist\\lib\\gdk-pixbuf-2.0\\2.10.0\\loaders\\pixbufloader_svg.dll",
        )
        result = relativize_loader_paths(cache, self.loaders, self.dist)
        validate_loaders_cache(result)
        self.assertIn(
            '"lib/gdk-pixbuf-2.0/2.10.0/loaders/pixbufloader_png.dll"', result
        )

    def test_unknown_module_basename_fails(self) -> None:
        cache = self._cache(
            "lib/loaders/pixbufloader_png.dll",
            "lib/loaders/pixbufloader_tiff.dll",
        )
        with self.assertRaisesRegex(PackagingError, "pixbufloader_tiff.dll"):
            relativize_loader_paths(cache, self.loaders, self.dist)


if __name__ == "__main__":
    unittest.main()
