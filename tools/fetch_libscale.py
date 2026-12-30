#!/usr/bin/env python3
"""Fetch the libscale release that conanfile.py requires into libscale/."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

REPOSITORY = "https://github.com/SpeedProg/libscale.git"


def required_version(conanfile: str) -> str:
    """Return the libscale version from the text of conanfile.py."""
    match = re.search(r'requires\("libscale/([0-9.]+)"\)', conanfile)
    if not match:
        raise SystemExit("error: conanfile.py does not require libscale/<version>")
    return match.group(1)


def git(*args: str, cwd: Path | None = None) -> str:
    """Run git and return its output; git reports its own errors."""
    result = subprocess.run(
        ["git", *args], cwd=cwd, check=True, stdout=subprocess.PIPE, text=True
    )
    return result.stdout.strip()


def fetch(target: Path, tag: str, repository: str = REPOSITORY) -> None:
    """Clone the tag into target, or switch an existing clean clone to it."""
    if not target.exists():
        git("-c", "advice.detachedHead=false", "clone", "--quiet", "--depth", "1",
            "--branch", tag, repository, str(target))
        print(f"Cloned libscale {tag} into {target}")
        return
    if not (target / ".git").exists():
        raise SystemExit(f"error: {target} exists but is not a git clone")
    if git("status", "--porcelain", cwd=target):
        raise SystemExit(f"error: {target} has uncommitted changes; commit or stash them first")
    # An existing clone may hold local work, so tags and branches are never overwritten.
    git("fetch", "--quiet", repository, f"refs/tags/{tag}:refs/tags/{tag}", cwd=target)
    git("checkout", "--quiet", "--detach", tag, cwd=target)
    print(f"Switched {target} to libscale {tag}")


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    version = required_version((root / "conanfile.py").read_text(encoding="utf-8"))
    try:
        fetch(root / "libscale", f"v{version}")
    except subprocess.CalledProcessError as error:
        return error.returncode
    return 0


if __name__ == "__main__":
    sys.exit(main())
