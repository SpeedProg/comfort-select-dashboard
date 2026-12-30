"""Tests for the version check and the libscale download."""

from __future__ import annotations

import contextlib
import io
import subprocess
import tempfile
import unittest
from pathlib import Path

from tools import check_versions as check
from tools import fetch_libscale as fetch

MANIFEST = """modules:
  - name: fmt
    sources:
      - type: archive
        url: https://example.org/download/12.1.0/fmt-12.1.0.zip
        sha256: 00
  - name: libscale
    sources:
      - type: git
        url: https://example.org/libscale.git
        tag: v0.1.2
        commit: aaa
  - name: dashboard
    sources:
      - type: dir
        path: .
"""
METAINFO = '<component><releases><release version="1.1.0"/><release version="1.0.0"/></releases></component>'


class CheckVersionsTest(unittest.TestCase):
    def test_reads_archive_and_git_modules(self) -> None:
        modules = check.flatpak_modules(MANIFEST)
        self.assertEqual({n: m["version"] for n, m in modules.items()},
                         {"fmt": "12.1.0", "libscale": "0.1.2"})
        self.assertEqual(modules["libscale"]["commit"], "aaa")

    def test_newest_release_and_tag_must_match(self) -> None:
        self.assertEqual(check.release_problems("1.1.0", METAINFO, "v1.1.0"), [])
        self.assertEqual(len(check.release_problems("1.0.0", METAINFO, None)), 1)
        self.assertEqual(len(check.release_problems("1.1.0", METAINFO, "v1.2.0")), 1)

    def test_graph_covers_indirect_libraries(self) -> None:
        graph = {"graph": {"nodes": {"0": {"ref": "conanfile"}, "1": {"ref": "fmt/12.0.0#abc"},
                                     "2": {"ref": "libscale/0.1.2"}}}}
        problems = check.flatpak_problems(check.flatpak_modules(MANIFEST),
                                          check.conan_versions("", graph))
        self.assertEqual(problems, ["Flatpak manifest has fmt 12.1.0, Conan has 12.0.0"])

    def test_missing_libscale_is_reported(self) -> None:
        self.assertEqual(len(check.flatpak_problems({}, {"libscale": "0.1.2"})), 1)

    def test_commit_must_belong_to_tag(self) -> None:
        module = check.flatpak_modules(MANIFEST)["libscale"]
        self.assertEqual(check.commit_problems(module, "aaa\trefs/tags/v0.1.2\n"), [])
        annotated = "bbb\trefs/tags/v0.1.2\naaa\trefs/tags/v0.1.2^{}\n"
        self.assertEqual(check.commit_problems(module, annotated), [])
        self.assertEqual(len(check.commit_problems(module, "ccc\trefs/tags/v0.1.2\n")), 1)
        self.assertEqual(len(check.commit_problems(module, "")), 1)


class FetchLibscaleTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.origin = Path(temporary.name) / "origin"
        self.target = Path(temporary.name) / "libscale"
        self.origin.mkdir()
        self.git("init", "--quiet")
        for tag in ("v1.0.0", "v1.1.0"):
            (self.origin / "version").write_text(tag, encoding="utf-8")
            self.git("add", "version")
            self.git("-c", "user.name=t", "-c", "user.email=t@example.org", "-c",
                     "commit.gpgsign=false", "commit", "--quiet", "-m", tag)
            self.git("-c", "tag.gpgsign=false", "tag", tag)

    def git(self, *args: str) -> None:
        subprocess.run(["git", *args], cwd=self.origin, check=True)

    def fetch(self, tag: str) -> str:
        with contextlib.redirect_stdout(io.StringIO()):
            fetch.fetch(self.target, tag, self.origin.as_uri())
        return (self.target / "version").read_text(encoding="utf-8")

    def test_reads_required_version(self) -> None:
        self.assertEqual(fetch.required_version('self.requires("libscale/0.1.2")'), "0.1.2")
        with self.assertRaises(SystemExit):
            fetch.required_version('self.requires("spdlog/1.0.0")')

    def test_clones_then_switches(self) -> None:
        self.assertEqual(self.fetch("v1.0.0"), "v1.0.0")
        self.assertEqual(self.fetch("v1.0.0"), "v1.0.0")
        self.assertEqual(self.fetch("v1.1.0"), "v1.1.0")

    def test_keeps_uncommitted_changes(self) -> None:
        self.fetch("v1.0.0")
        (self.target / "version").write_text("edited", encoding="utf-8")
        with self.assertRaises(SystemExit):
            self.fetch("v1.1.0")
        self.assertEqual((self.target / "version").read_text(encoding="utf-8"), "edited")

    def test_leaves_unrelated_directory_alone(self) -> None:
        self.target.mkdir()
        with self.assertRaises(SystemExit):
            self.fetch("v1.0.0")


if __name__ == "__main__":
    unittest.main()
