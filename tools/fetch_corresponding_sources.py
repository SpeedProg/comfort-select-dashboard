#!/usr/bin/env python3
"""Download exact MSYS2 corresponding-source archives as separate assets.

Run after ``stage_windows_licenses.py``.  Source archives are never written
inside the application distribution.  A successful run updates the application
manifest, writes ``CORRESPONDING-SOURCE.txt`` there, and creates a separate
output directory containing the archives, ``README-SOURCES.txt`` and
``SHA256SUMS``.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path, PurePosixPath
import re
import socket
import subprocess
import sys
import tempfile
from typing import Callable, Dict, List, Optional, Sequence, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlsplit
from urllib.request import Request, urlopen

try:
    from .stage_windows_licenses import (
        CORRESPONDING_SOURCE_PATH,
        MANIFEST_PATH,
        MSYS2_NOTICES_PATH,
        SCHEMA_VERSION,
        StageError,
        render_notices,
        sha256_file,
        source_archive_candidates,
    )
except ImportError:  # Direct execution: python3 tools/fetch_corresponding_sources.py
    from stage_windows_licenses import (
        CORRESPONDING_SOURCE_PATH,
        MANIFEST_PATH,
        MSYS2_NOTICES_PATH,
        SCHEMA_VERSION,
        StageError,
        render_notices,
        sha256_file,
        source_archive_candidates,
    )


SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ARCHIVE_MAGIC = {
    ".src.tar.zst": b"\x28\xb5\x2f\xfd",
    ".src.tar.xz": b"\xfd7zXZ\x00",
    ".src.tar.gz": b"\x1f\x8b",
}


class SourceError(Exception):
    """A missing or unverifiable source archive which stops the release."""


class SourceDownloadError(SourceError):
    """A single candidate could not be downloaded; another format may exist."""


DEFAULT_KEYRING = "/usr/share/pacman/keyrings/msys2.gpg"
SignatureVerifier = Callable[[Path, Path], None]
SrcInfoReader = Callable[[Path], str]


def _command_detail(result: subprocess.CompletedProcess[bytes]) -> str:
    output = (result.stderr or result.stdout or b"").decode("utf-8", errors="replace")
    return " ".join(output.split()) or "command exited with status %d" % result.returncode


def verify_archive_signature(
    archive: Path,
    signature: Path,
    keyring: str = DEFAULT_KEYRING,
    gpg_executable: str = "gpg",
) -> None:
    """Authenticate an archive with only the installed MSYS2 pacman keyring."""
    if not archive.is_file() or archive.stat().st_size == 0:
        raise SourceError("cannot verify a missing or empty source archive: %s" % archive)
    if not signature.is_file() or signature.stat().st_size == 0:
        raise SourceError("required source signature is missing or empty: %s" % signature)
    if not keyring:
        raise SourceError("an MSYS2 pacman keyring is required for source verification")

    def _run_gpg(
        command: Sequence[str], cwd: Optional[str] = None
    ) -> subprocess.CompletedProcess[bytes]:
        try:
            return subprocess.run(
                list(command), stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False, timeout=120, cwd=cwd
            )
        except FileNotFoundError as exc:
            raise SourceError("gpg was not found; cannot authenticate %s" % archive.name) from exc
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SourceError(
                "gpg signature verification failed for %s: %s" % (archive.name, exc)
            ) from exc

    with tempfile.TemporaryDirectory(prefix="msys2-keyring-") as workdir:
        # pacman ships msys2.gpg ASCII-armored, which gpg --keyring cannot read
        # directly (keydb_search fails with "invalid packet").  Dearmor it into a
        # binary keyring first; the keyring path is an MSYS path that only gpg --
        # not native-Windows Python -- can resolve, so gpg reads it.  gpg --keyring
        # also misreads an absolute Windows path ("D:" looks like a key-resource
        # URL), so run gpg inside the temp directory and name the keyring with a
        # relative "./" path.  A keyring that is already binary makes --dearmor
        # fail, so fall back to using it directly.  See msys2/MINGW-packages#7897.
        relative_keyring = "./msys2-keyring.gpg"
        dearmor = _run_gpg(
            [gpg_executable, "--batch", "--yes", "--no-tty", "--output", relative_keyring, "--dearmor", keyring],
            cwd=workdir,
        )
        verify_keyring = relative_keyring if dearmor.returncode == 0 else keyring
        # gpg runs in workdir so the keyring name stays relative; the signature
        # and archive operands must therefore be absolute (they are relative to
        # the real CWD, which Python -- not the subprocess -- still sits in).
        # Unlike --keyring, --verify operands are not parsed as resource URLs,
        # so an absolute "D:\\..." path is fine for them.
        signature_operand = os.path.abspath(str(signature))
        archive_operand = os.path.abspath(str(archive))
        result = _run_gpg(
            [
                gpg_executable,
                "--batch",
                "--no-tty",
                "--no-default-keyring",
                "--keyring",
                verify_keyring,
                "--trust-model",
                "always",
                "--verify",
                signature_operand,
                archive_operand,
            ],
            cwd=workdir,
        )
    if result.returncode != 0:
        raise SourceError(
            "MSYS2 signature verification failed for %s using keyring %s "
            "(a missing signature key or keyring stops the release): %s"
            % (archive.name, keyring, _command_detail(result))
        )


def extract_srcinfo(archive: Path, tar_executable: str = "tar") -> str:
    """Extract the sole .SRCINFO member using the system tar implementation."""
    if not archive.is_file() or archive.stat().st_size == 0:
        raise SourceError("cannot inspect a missing or empty source archive: %s" % archive)

    def run(arguments: Sequence[str]) -> subprocess.CompletedProcess[bytes]:
        try:
            return subprocess.run(
                [tar_executable, *arguments],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
                timeout=120,
            )
        except FileNotFoundError as exc:
            raise SourceError("system tar was not found; cannot inspect %s" % archive.name) from exc
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SourceError("tar failed while inspecting %s: %s" % (archive.name, exc)) from exc

    listing = run(["-tf", str(archive)])
    if listing.returncode != 0:
        raise SourceError("cannot list source archive %s: %s" % (archive.name, _command_detail(listing)))
    try:
        names = listing.stdout.decode("utf-8").splitlines()
    except UnicodeDecodeError as exc:
        raise SourceError("source archive member names are not UTF-8: %s" % archive.name) from exc
    members = []
    for name in names:
        member = PurePosixPath(name)
        if member.name != ".SRCINFO":
            continue
        if member.is_absolute() or ".." in member.parts:
            raise SourceError("unsafe .SRCINFO member in %s: %s" % (archive.name, name))
        members.append(member.as_posix())
    if len(members) != 1:
        raise SourceError(
            "source archive %s must contain exactly one .SRCINFO member; found %d"
            % (archive.name, len(members))
        )
    extracted = run(["-xOf", str(archive), "--", members[0]])
    if extracted.returncode != 0:
        raise SourceError("cannot extract .SRCINFO from %s: %s" % (archive.name, _command_detail(extracted)))
    try:
        content = extracted.stdout.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SourceError(".SRCINFO in %s is not UTF-8" % archive.name) from exc
    if not content.strip():
        raise SourceError(".SRCINFO in %s is empty" % archive.name)
    return content


def validate_srcinfo(content: str, expected_base: str, expected_version: str) -> Dict[str, str]:
    """Require .SRCINFO to identify the exact pkgbase and epoch:pkgver-pkgrel."""
    fields: Dict[str, str] = {}
    for line in content.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = (part.strip() for part in stripped.split("=", 1))
        if key not in {"pkgbase", "pkgver", "pkgrel", "epoch"}:
            continue
        if not value or key in fields:
            raise SourceError(".SRCINFO has an empty or duplicate %s field" % key)
        fields[key] = value
    missing = [key for key in ("pkgbase", "pkgver", "pkgrel") if key not in fields]
    if missing:
        raise SourceError(".SRCINFO is missing required field(s): %s" % ", ".join(missing))
    if fields["pkgbase"] != expected_base:
        raise SourceError(
            ".SRCINFO pkgbase mismatch: expected %s, got %s"
            % (expected_base, fields["pkgbase"])
        )
    version = "%s-%s" % (fields["pkgver"], fields["pkgrel"])
    if "epoch" in fields:
        version = "%s:%s" % (fields["epoch"], version)
    if version != expected_version:
        raise SourceError(
            ".SRCINFO version mismatch for %s: expected %s, got %s"
            % (expected_base, expected_version, version)
        )
    return {"pkgbase": fields["pkgbase"], "version": version}


def _archive_suffix(filename: str) -> str:
    for suffix in ARCHIVE_MAGIC:
        if filename.endswith(suffix):
            return suffix
    raise SourceError("not a supported MSYS2 source archive filename: %s" % filename)


def archive_name_from_url(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc != "repo.msys2.org":
        raise SourceError("refusing non-MSYS2 source URL: %s" % url)
    if not parsed.path.startswith("/mingw/sources/"):
        raise SourceError("unexpected MSYS2 source repository path: %s" % url)
    if parsed.query or parsed.fragment:
        raise SourceError("source archive URL must not contain a query or fragment: %s" % url)
    filename = unquote(parsed.path.rsplit("/", 1)[-1])
    if not filename or filename in {".", ".."} or any(char in filename for char in "/\\\x00"):
        raise SourceError("unsafe source archive URL: %s" % url)
    _archive_suffix(filename)
    return filename


def verify_source_archive(path: Path, url: str, expected_sha256: Optional[str] = None) -> str:
    """Verify presence, archive magic, optional known hash, and return SHA256."""
    if not path.is_file() or path.stat().st_size == 0:
        raise SourceError("source archive is missing or empty: %s" % path)
    filename = archive_name_from_url(url)
    suffix = _archive_suffix(filename)
    with path.open("rb") as handle:
        magic = handle.read(len(ARCHIVE_MAGIC[suffix]))
    if magic != ARCHIVE_MAGIC[suffix]:
        raise SourceError("downloaded file is not a valid %s archive: %s" % (suffix, url))
    actual = sha256_file(path)
    if expected_sha256 is not None:
        if not SHA256_RE.fullmatch(expected_sha256):
            raise SourceError("invalid expected SHA256 in manifest for %s" % filename)
        if actual != expected_sha256:
            raise SourceError(
                "SHA256 mismatch for %s: expected %s, got %s"
                % (filename, expected_sha256, actual)
            )
    return actual


def download_archive(url: str, destination: Path, timeout: int = 120) -> None:
    """Download one URL to an already-named temporary file."""
    request = Request(url, headers={"User-Agent": "comfort-select-dashboard-source-staging/1"})
    expected_length: Optional[int] = None
    try:
        with urlopen(request, timeout=timeout) as response:  # noqa: S310 - fixed HTTPS repo URL
            status = getattr(response, "status", 200)
            if status != 200:
                raise SourceDownloadError("HTTP %s for %s" % (status, url))
            length = response.headers.get("Content-Length")
            if length is not None:
                try:
                    expected_length = int(length)
                except ValueError as exc:
                    raise SourceDownloadError("invalid Content-Length for %s" % url) from exc
            with destination.open("wb") as output:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    output.write(chunk)
    except HTTPError as exc:
        raise SourceDownloadError("HTTP %s for %s" % (exc.code, url)) from exc
    except (URLError, TimeoutError, socket.timeout) as exc:
        raise SourceDownloadError("download failed for %s: %s" % (url, exc)) from exc
    if expected_length is not None and destination.stat().st_size != expected_length:
        raise SourceDownloadError(
            "incomplete download for %s: expected %d bytes, got %d"
            % (url, expected_length, destination.stat().st_size)
        )


def _write_atomic(path: Path, content: str) -> None:
    if not content:
        raise SourceError("refusing to generate empty file %s" % path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _separate_directories(dist: Path, output: Path) -> None:
    dist_resolved = dist.resolve()
    output_resolved = output.resolve()
    if dist_resolved == output_resolved:
        raise SourceError("source output must be separate from the application distribution")
    try:
        output_resolved.relative_to(dist_resolved)
    except ValueError:
        pass
    else:
        raise SourceError("source output must not be inside the application distribution")
    try:
        dist_resolved.relative_to(output_resolved)
    except ValueError:
        pass
    else:
        raise SourceError("application distribution must not be inside the source output")


def _load_manifest(dist: Path) -> Tuple[Dict[str, object], Path]:
    path = dist.joinpath(*MANIFEST_PATH.parts)
    try:
        with path.open(encoding="utf-8") as handle:
            manifest = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise SourceError("cannot read staged manifest %s: %s" % (path, exc)) from exc
    if not isinstance(manifest, dict) or manifest.get("schema_version") != SCHEMA_VERSION:
        raise SourceError("unsupported or invalid MSYS2 manifest schema in %s" % path)
    if not isinstance(manifest.get("packages"), list) or not isinstance(manifest.get("files"), list):
        raise SourceError("MSYS2 manifest has no valid packages/files lists")
    return manifest, path


def _source_plans(manifest: Dict[str, object]) -> Dict[Tuple[str, str], Dict[str, object]]:
    """Build one deduplicated download plan per exact package base/version."""
    plans: Dict[Tuple[str, str], Dict[str, object]] = {}
    for package in manifest["packages"]:  # type: ignore[index]
        if not isinstance(package, dict):
            raise SourceError("invalid package entry in manifest")
        source = package.get("corresponding_source")
        if not isinstance(source, dict):
            raise SourceError("package %s has no corresponding-source record" % package.get("name"))
        if not source.get("required"):
            continue
        name = str(package.get("name", ""))
        base = str(source.get("package_base") or package.get("base") or "")
        version = str(source.get("version") or package.get("version") or "")
        if not name or not base or not version:
            raise SourceError("incomplete package/base/version metadata for %s" % (name or "unknown"))
        candidates = source.get("candidates")
        if candidates is None:
            if source.get("url"):
                candidates = [source["url"]]
            else:
                candidates = source_archive_candidates(base, version)
        if not isinstance(candidates, list) or not candidates or not all(isinstance(url, str) for url in candidates):
            raise SourceError("no valid source candidates for %s" % name)
        for url in candidates:
            archive_name_from_url(url)
        expected = source.get("sha256")
        if expected is not None and (not isinstance(expected, str) or not SHA256_RE.fullmatch(expected)):
            raise SourceError("invalid source SHA256 for %s" % name)
        key = (base, version)
        plan_signature = (candidates, expected)
        if key in plans:
            if plans[key]["signature"] != plan_signature:
                raise SourceError("split packages disagree about source for %s %s" % key)
            plans[key]["packages"].append(name)  # type: ignore[union-attr]
            continue
        plans[key] = {
            "base": base,
            "version": version,
            "candidates": candidates,
            "expected": expected,
            "signature": plan_signature,
            "packages": [name],
        }
    return plans


def _verified_result(
    base: str,
    version: str,
    url: str,
    filename: str,
    archive: Path,
    signature: Path,
    expected: Optional[str],
    signature_verifier: SignatureVerifier,
    srcinfo_reader: SrcInfoReader,
) -> Dict[str, object]:
    """Run every authenticity and identity check before source availability."""
    digest = verify_source_archive(archive, url, expected)
    if not signature.is_file() or signature.stat().st_size == 0:
        raise SourceError("required source signature is missing or empty: %s" % signature)
    signature_verifier(archive, signature)
    content = srcinfo_reader(archive)
    if not isinstance(content, str):
        raise SourceError(".SRCINFO reader returned non-text content for %s" % archive.name)
    validate_srcinfo(content, base, version)
    return {
        "package_base": base,
        "version": version,
        "archive": filename,
        "url": url,
        "sha256": digest,
        "signature_url": url + ".sig",
        "signature_sha256": sha256_file(signature),
    }


def _fetch_plan(
    plan: Dict[str, object],
    output: Path,
    downloader: object,
    signature_verifier: SignatureVerifier = verify_archive_signature,
    srcinfo_reader: SrcInfoReader = extract_srcinfo,
) -> Dict[str, object]:
    base = str(plan["base"])
    version = str(plan["version"])
    expected = plan["expected"]
    assert expected is None or isinstance(expected, str)
    candidates = plan["candidates"]
    assert isinstance(candidates, list)

    errors: List[str] = []
    for url in candidates:
        filename = archive_name_from_url(url)
        destination = output / filename
        if destination.exists():
            if expected is None:
                raise SourceError(
                    "unverified pre-existing source archive %s; remove it or provide its manifest hash"
                    % destination
                )
            # A completed manifest pins the exact URL and archive hash. The
            # retained adjacent signature and .SRCINFO are checked on reruns too.
            return _verified_result(
                base,
                version,
                url,
                filename,
                destination,
                destination.with_name(filename + ".sig"),
                expected,
                signature_verifier,
                srcinfo_reader,
            )
        temporary = output / (filename + ".part")
        signature_temporary = output / (filename + ".sig.part")
        if temporary.exists() or signature_temporary.exists():
            raise SourceError(
                "stale partial download must be removed before continuing: %s"
                % (temporary if temporary.exists() else signature_temporary)
            )
        try:
            downloader(url, temporary)  # type: ignore[operator]
            try:
                downloader(url + ".sig", signature_temporary)  # type: ignore[operator]
            except SourceDownloadError as exc:
                raise SourceError(
                    "required source signature download failed for %s: %s" % (url + ".sig", exc)
                ) from exc
            result = _verified_result(
                base,
                version,
                url,
                filename,
                temporary,
                signature_temporary,
                expected,
                signature_verifier,
                srcinfo_reader,
            )
            os.replace(temporary, destination)
            os.replace(signature_temporary, destination.with_name(destination.name + ".sig"))
            return result
        except SourceDownloadError as exc:
            # Only a missing archive may fall through to an older compression
            # format. A downloaded archive without authentic metadata is fatal.
            errors.append(str(exc))
        finally:
            if temporary.exists():
                temporary.unlink()
            if signature_temporary.exists():
                signature_temporary.unlink()
    raise SourceError(
        "no downloadable/verifiable corresponding source for %s %s; attempts: %s"
        % (base, version, "; ".join(errors) or "none")
    )


def _corresponding_source_text(manifest: Dict[str, object]) -> str:
    lines = [
        "MSYS2 corresponding source for the shipped Windows binaries",
        "===========================================================",
        "",
        "These archives are separate release assets in dist-sources/. They are not",
        "inside the application ZIP. Publish dist-sources/ alongside the binary",
        "archive. Package base and version identify the exact installed MSYS2",
        "binary packages recorded in manifest.json.",
        "",
    ]
    required_count = 0
    for package in manifest["packages"]:  # type: ignore[index]
        source = package["corresponding_source"]
        if not source["required"]:
            continue
        required_count += 1
        if source.get("status") != "available":
            raise SourceError("required source for %s is not available" % package["name"])
        lines.extend(
            [
                "Binary package: %s" % package["name"],
                "Installed version: %s" % package["version"],
                "Package base: %s" % source["package_base"],
                "Source archive version: %s" % source["version"],
                "Archive: dist-sources/%s" % source["archive"],
                "Exact URL: %s" % source["url"],
                "SHA256: %s" % source["sha256"],
                "",
            ]
        )
    if not required_count:
        lines.append("No staged MSYS2 package requires a corresponding-source archive.")
        lines.append("")
    return "\n".join(lines)


def _readme(results: Sequence[Dict[str, object]]) -> str:
    lines = [
        "Comfort Select Dashboard - MSYS2 corresponding-source offer",
        "===========================================================",
        "",
        "This directory is a separate release asset from the self-contained",
        "Windows application archive. It offers the exact MSYS2 source-only",
        "archives corresponding to copyleft or unclear-licensed binary packages",
        "bundled with that application. The binary package names, installed",
        "versions, exact URLs and hashes are in the application's",
        "share/licenses/msys2/manifest.json and CORRESPONDING-SOURCE.txt.",
        "",
        "Publish this complete directory, including SHA256SUMS, alongside the",
        "Windows binary release asset. These source archives are not needed to run",
        "the application and must not be packed inside its ZIP file.",
        "",
        "Downloaded archives (package base and installed source version):",
        "",
    ]
    if not results:
        lines.append("  (none: all staged MSYS2 packages have permissive-only metadata)")
    for result in results:
        lines.append(
            "  %s\n    Base: %s\n    Version: %s\n    URL: %s"
            % (result["archive"], result["package_base"], result["version"], result["url"])
        )
    lines.extend(["", "Verify archives with: sha256sum -c SHA256SUMS", ""])
    return "\n".join(lines)


def fetch_corresponding_sources(
    dist: os.PathLike[str] | str,
    output: os.PathLike[str] | str,
    downloader: object = download_archive,
    signature_verifier: SignatureVerifier = verify_archive_signature,
    srcinfo_reader: SrcInfoReader = extract_srcinfo,
) -> Dict[str, object]:
    """Authenticate, identify, hash, and record every required source archive."""
    dist_path = Path(dist)
    output_path = Path(output)
    _separate_directories(dist_path, output_path)
    manifest, manifest_path = _load_manifest(dist_path)
    plans = _source_plans(manifest)
    output_path.mkdir(parents=True, exist_ok=True)

    results: Dict[Tuple[str, str], Dict[str, object]] = {}
    for key in sorted(plans):
        result = _fetch_plan(
            plans[key], output_path, downloader, signature_verifier, srcinfo_reader
        )
        result["required"] = True
        result["status"] = "available"
        result["separate_release_asset"] = True
        result["release_asset"] = "dist-sources/%s" % result["archive"]
        results[key] = result

    for package in manifest["packages"]:  # type: ignore[index]
        source = package["corresponding_source"]
        if not source["required"]:
            continue
        key = (str(source.get("package_base") or package["base"]), str(source.get("version") or package["version"]))
        package["corresponding_source"] = dict(results[key])

    ordered_results = [results[key] for key in sorted(results)]
    for result in ordered_results:
        archive = output_path / str(result["archive"])
        result["sha256"] = verify_source_archive(archive, str(result["url"]), str(result["sha256"]))

    sums = "".join(
        "%s  %s\n" % (result["sha256"], PurePosixPath(str(result["archive"])).as_posix())
        for result in ordered_results
    )
    _write_atomic(output_path / "SHA256SUMS", sums or "# No source archives are required.\n")
    _write_atomic(output_path / "README-SOURCES.txt", _readme(ordered_results))

    refreshed_notices = (
        (CORRESPONDING_SOURCE_PATH, _corresponding_source_text(manifest)),
        (MSYS2_NOTICES_PATH, render_notices(manifest["packages"])),  # type: ignore[arg-type]
    )
    refreshed_paths = {relative.as_posix() for relative, _ in refreshed_notices}
    files = [entry for entry in manifest["files"] if entry.get("path") not in refreshed_paths]  # type: ignore[index]
    for relative, content in refreshed_notices:
        generated_path = dist_path.joinpath(*relative.parts)
        _write_atomic(generated_path, content)
        normalized = relative.as_posix()
        files.append(
            {
                "path": normalized,
                "source_path": normalized,
                "package": "msys2-meta",
                "sha256": sha256_file(generated_path),
            }
        )
    manifest["files"] = sorted(files, key=lambda entry: entry["path"])
    manifest["packages"] = sorted(manifest["packages"], key=lambda package: package["name"])  # type: ignore[index]
    _write_atomic(manifest_path, json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return manifest


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", required=True, help="application distribution with the staged manifest")
    parser.add_argument("--output", required=True, help="separate source release-asset directory")
    parser.add_argument("--gpg", default="gpg", help="GPG executable (default: gpg)")
    parser.add_argument("--tar", default="tar", help="system tar executable (default: tar)")
    parser.add_argument(
        "--keyring",
        default=DEFAULT_KEYRING,
        help="MSYS2 pacman keyring (default: %(default)s)",
    )
    arguments = parser.parse_args(argv)

    def signature_verifier(archive: Path, signature: Path) -> None:
        verify_archive_signature(archive, signature, arguments.keyring, arguments.gpg)

    def srcinfo_reader(archive: Path) -> str:
        return extract_srcinfo(archive, arguments.tar)

    try:
        manifest = fetch_corresponding_sources(
            arguments.dist,
            arguments.output,
            signature_verifier=signature_verifier,
            srcinfo_reader=srcinfo_reader,
        )
    except (SourceError, StageError, OSError) as exc:
        print("STOP THE RELEASE: %s" % exc, file=sys.stderr)
        return 1
    required = sum(
        1
        for package in manifest["packages"]  # type: ignore[index]
        if package["corresponding_source"]["required"]
    )
    print("Verified corresponding sources for %d package(s) in the separate source asset." % required)
    return 0


if __name__ == "__main__":
    sys.exit(main())
