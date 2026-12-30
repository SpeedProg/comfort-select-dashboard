#!/usr/bin/env python3
"""Check that versions stated in more than one place agree.

* The AppStream metadata lists the version from CMakeLists.txt as its newest release, and a
  release tag (``--tag``) matches it.
* The Flatpak manifest uses the library versions that Conan resolves. Pass the output of
  ``conan graph info . --format=json`` with ``--graph`` to compare every library, including those
  that come through libscale. Without it, only the direct requirements in conanfile.py are checked.
* The libscale commit in the Flatpak manifest is the one its tag points to (``--remote``).
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

APP_ID = "de.speedprog.comfort-select-dashboard"


def project_version(cmake: str) -> str:
    """Return the version from the text of the root CMakeLists.txt."""
    match = re.search(r"project\(ComfortSelectDashboard VERSION ([0-9.]+)", cmake)
    if not match:
        raise SystemExit("error: no project version found in CMakeLists.txt")
    return match.group(1)


def flatpak_modules(manifest: str) -> dict[str, dict[str, str]]:
    """Return version, and for git sources URL and commit, of each versioned module."""
    modules = {}
    for block in re.split(r"^  - name: ", manifest, flags=re.MULTILINE)[1:]:
        name = block.split("\n", 1)[0].strip()
        fields = dict(re.findall(r"^\s+(?:- )?(url|tag|commit): (\S+)$", block, re.MULTILINE))
        versions = re.findall(r"\d+(?:\.\d+)+", fields.get("tag") or fields.get("url", ""))
        if versions:
            modules[name] = {**fields, "version": versions[-1]}
    return modules


def conan_versions(conanfile: str, graph: dict | None) -> dict[str, str]:
    """Return library versions from the Conan graph, or else from conanfile.py."""
    if graph is None:
        return dict(re.findall(r'requires\("([\w-]+)/([0-9.]+)"\)', conanfile))
    refs = (node.get("ref") or "" for node in graph["graph"]["nodes"].values())
    return dict(re.findall(r"^([\w-]+)/([0-9.]+)", "\n".join(refs), re.MULTILINE))


def release_problems(version: str, metainfo: str, tag: str | None) -> list[str]:
    """Compare the project version with the AppStream metadata and the release tag."""
    problems = []
    release = ET.fromstring(metainfo).find("releases/release")
    newest = None if release is None else release.get("version")
    if newest != version:
        problems.append(f"newest AppStream release is {newest}, CMakeLists.txt has {version}")
    if tag is not None and tag != f"v{version}":
        problems.append(f"tag {tag} does not match CMakeLists.txt version {version}")
    return problems


def flatpak_problems(modules: dict[str, dict[str, str]], conan: dict[str, str]) -> list[str]:
    """Compare the Flatpak modules with the Conan libraries of the same name."""
    if "libscale" not in modules or "libscale" not in conan:
        return ["libscale is missing from the Flatpak manifest or the Conan requirements"]
    return [
        f"Flatpak manifest has {name} {modules[name]['version']}, Conan has {conan[name]}"
        for name in sorted(modules.keys() & conan.keys())
        if modules[name]["version"] != conan[name]
    ]


def commit_problems(module: dict[str, str], ls_remote: str) -> list[str]:
    """Compare the pinned commit with the tag in the output of git ls-remote."""
    refs = {ref: sha for sha, ref in (line.split("\t") for line in ls_remote.splitlines())}
    ref = f"refs/tags/{module['tag']}"
    # An annotated tag has its own hash; the ^{} entry is the commit.
    commit = refs.get(ref + "^{}", refs.get(ref))
    if commit is None:
        return [f"{module['url']} has no tag {module['tag']}"]
    if commit != module["commit"]:
        return [f"Flatpak commit {module['commit']} is not {module['tag']} ({commit})"]
    return []


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--tag", help="release tag that must match the project version")
    parser.add_argument("--graph", type=Path, help="output of conan graph info --format=json")
    parser.add_argument("--remote", action="store_true", help="look up the libscale tag")
    args = parser.parse_args()

    root = Path(__file__).resolve().parent.parent

    def read(path: str) -> str:
        return (root / path).read_text(encoding="utf-8")

    version = project_version(read("CMakeLists.txt"))
    modules = flatpak_modules(read(f"{APP_ID}.yml"))
    graph = json.loads(args.graph.read_text(encoding="utf-8")) if args.graph else None
    conan = conan_versions(read("conanfile.py"), graph)

    problems = release_problems(version, read(f"resources/{APP_ID}.metainfo.xml"), args.tag)
    problems += flatpak_problems(modules, conan)
    if args.remote and "libscale" in modules:
        module = modules["libscale"]
        listing = subprocess.run(
            ["git", "ls-remote", module["url"], f"refs/tags/{module['tag']}*"],
            check=True, stdout=subprocess.PIPE, text=True,
        ).stdout
        problems += commit_problems(module, listing)

    for problem in problems:
        print(f"error: {problem}", file=sys.stderr)
    if not problems:
        compared = ", ".join(f"{n} {conan[n]}" for n in sorted(modules.keys() & conan.keys()))
        print(f"Version {version} is consistent. Flatpak matches Conan for: {compared}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
