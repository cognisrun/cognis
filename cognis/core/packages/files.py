"""Read package files without extracting uploaded archives to disk."""

from __future__ import annotations

import re
import stat
import zlib
from collections.abc import Mapping
from copy import copy
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from types import MappingProxyType
from typing import Protocol
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

MAX_PACKAGE_BYTES = 20 * 1024**2
MAX_PACKAGE_ENTRIES = 500
MAX_ENTRY_BYTES = 5 * 1024**2
_CHUNK = 64 * 1024


class PackageFileError(ValueError):
    """A package member is unsafe or cannot be read."""

    def __init__(self, path: str, message: str) -> None:
        super().__init__(message)
        self.path = path


class PackageFileLimitError(PackageFileError):
    """A package exceeded a read limit."""


def pack_archive(entries: Mapping[str, bytes]) -> bytes:
    """A deterministic ZIP of package files: sorted entries, fixed timestamps and modes."""
    buffer = BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
        for path, data in sorted(entries.items()):
            info = ZipInfo(path, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(info, data, compress_type=ZIP_DEFLATED)
    return buffer.getvalue()


class PackageFiles(Protocol):
    """Read-only interface for the relative files in one package."""

    def read_text(self, path: str) -> str:
        """Read a UTF-8 text file."""
        ...

    def read_bytes(self, path: str, limit: int) -> bytes:
        """Read a file, failing if it exceeds the byte limit."""
        ...

    def exists(self, path: str) -> bool:
        """Return whether a relative path names a file."""
        ...

    def list(self, prefix: str = "") -> list[str]:
        """List sorted file paths under a directory, relative to the root."""
        ...


class DirectoryPackageFiles:
    """Read a package already present on the local filesystem."""

    def __init__(self, root: Path) -> None:
        self._root = root.resolve()

    def _path(self, path: str) -> Path:
        from cognis.core.packages.manifest import _asset_path

        return _asset_path(self._root, path)

    def read_text(self, path: str) -> str:
        """Read a UTF-8 text file within the package root."""
        target = self._path(path)
        if not target.is_file():
            raise FileNotFoundError(path)
        return target.read_text(encoding="utf-8")

    def read_bytes(self, path: str, limit: int) -> bytes:
        """Read at most the requested number of bytes, or fail."""
        if limit < 0:
            raise ValueError("the byte limit cannot be negative")
        target = self._path(path)
        if not target.is_file():
            raise FileNotFoundError(path)
        with target.open("rb") as file:
            data = file.read(limit + 1)
        if len(data) > limit:
            raise PackageFileLimitError(path, f"file exceeds {limit} bytes")
        return data

    def exists(self, path: str) -> bool:
        """Return whether the relative file is present within the package root."""
        return self._path(path).is_file()

    def list(self, prefix: str = "") -> list[str]:
        """List files without following aliases to different directories."""
        base = self._root / prefix
        if prefix and self._path(prefix) != base:
            return []
        return sorted(
            path.relative_to(self._root).as_posix()
            for path in base.rglob("*")
            if path.is_file() and path.resolve().parent == path.parent
        )


def _zip_path(path: str) -> str:
    name = path.replace("\\", "/")
    parts = name.split("/")
    if "\0" in name or name.startswith("/") or re.match(r"[a-zA-Z]:", name) or ".." in parts:
        raise PackageFileError(path, "this path is not a safe relative package path")
    normalized = "/".join(part for part in parts if part not in {"", "."})
    if not normalized or re.match(r"[a-zA-Z]:", normalized):
        raise PackageFileError(path, "this path is not a safe relative package path")
    return normalized


@dataclass
class _ArchiveBudget:
    entries: int = 0
    declared_bytes: int = 0
    read_bytes: int = 0

    def check_headers(self, members: list[ZipInfo], path: str) -> None:
        self.entries += len(members)
        if self.entries > MAX_PACKAGE_ENTRIES:
            raise PackageFileLimitError(path, "package and skills exceed 500 entries in total")
        for member in members:
            if member.file_size > MAX_ENTRY_BYTES:
                raise PackageFileLimitError(
                    member.orig_filename, "this entry exceeds 5 MiB inflated"
                )
            self.declared_bytes += member.file_size
        if self.declared_bytes > MAX_PACKAGE_BYTES:
            raise PackageFileLimitError(path, "package and skills exceed 20 MiB inflated in total")


def _read_member(archive: ZipFile, member: ZipInfo, budget: _ArchiveBudget) -> bytes:
    path = member.orig_filename
    if member.compress_type not in {ZIP_STORED, ZIP_DEFLATED} or member.flag_bits & 1:
        raise PackageFileError(path, "use an unencrypted stored or deflated ZIP entry")
    # ZipExtFile normally truncates output to the advertised size. Let it expose
    # a mismatch while still placing a hard ceiling on inflation.
    actual = copy(member)
    remaining = MAX_PACKAGE_BYTES - budget.read_bytes
    actual.file_size = min(member.file_size, MAX_ENTRY_BYTES, remaining) + 1
    output = bytearray()
    with archive.open(actual) as stream:
        while chunk := stream.read(min(_CHUNK, actual.file_size - len(output))):
            output.extend(chunk)
            if len(output) > MAX_ENTRY_BYTES:
                raise PackageFileLimitError(path, "this entry exceeds 5 MiB inflated")
            if len(output) > remaining:
                raise PackageFileLimitError(path, "package and skills exceed 20 MiB inflated")
            if len(output) > member.file_size:
                raise PackageFileError(path, "inflated size does not match the ZIP header")
    if len(output) != member.file_size:
        raise PackageFileError(path, "inflated size does not match the ZIP header")
    budget.read_bytes += len(output)
    return bytes(output)


def _read_zip(data: bytes, budget: _ArchiveBudget, path: str) -> dict[str, bytes]:
    location = path or "archive"
    try:
        with ZipFile(BytesIO(data)) as archive:
            members = archive.infolist()
            budget.check_headers(members, location)
            names: dict[str, ZipInfo] = {}
            seen: dict[str, str] = {}
            for member in members:
                location = member.orig_filename
                name = _zip_path(location)
                mode = stat.S_IFMT(member.external_attr >> 16)
                if mode == stat.S_IFLNK:
                    raise PackageFileError(location, "symbolic links are not allowed")
                if (
                    mode not in {0, stat.S_IFREG}
                    or location.endswith(("/", "\\"))
                    or member.external_attr & 0x10
                ):
                    raise PackageFileError(location, "only regular files are allowed")
                folded = name.casefold()
                if folded in seen:
                    raise PackageFileError(location, "duplicate path after normalization")
                seen[folded] = location
                names[name] = member
            for name, location in seen.items():
                parent = name
                while "/" in parent:
                    parent = parent.rsplit("/", 1)[0]
                    if parent in seen:
                        raise PackageFileError(location, "a file cannot also be a directory")
            entries = {}
            for name, member in names.items():
                location = member.orig_filename
                entries[name] = _read_member(archive, member, budget)
            return entries
    except PackageFileError as exc:
        if path and exc.path != path:
            raise type(exc)(f"{path}!/{exc.path}", str(exc)) from exc
        raise
    except (BadZipFile, EOFError, NotImplementedError, UnicodeError, zlib.error) as exc:
        location = f"{path}!/{location}" if path and location != path else location
        raise PackageFileError(
            location, "this ZIP is damaged or uses an unsupported format"
        ) from exc


class ZipPackageFiles:
    """Open and fully check an uploaded archive and its nested skills before parsing."""

    def __init__(self, data: bytes) -> None:
        budget = _ArchiveBudget()
        self._entries = _read_zip(data, budget, "")
        self._skills = {
            path: _read_zip(content, budget, path)
            for path, content in self._entries.items()
            if path.casefold().startswith("skills/") and path.casefold().endswith(".cognispkg")
        }

    @property
    def skill_archives(self) -> Mapping[str, Mapping[str, bytes]]:
        """The members of each nested ``skills/*.cognispkg``, by archive path (checked)."""
        return MappingProxyType(self._skills)

    def read_text(self, path: str) -> str:
        """Read a validated archive member as UTF-8 text."""
        return self.read_bytes(path, MAX_ENTRY_BYTES).decode("utf-8")

    def read_bytes(self, path: str, limit: int) -> bytes:
        """Return an already bounded member, subject to the caller's limit."""
        if limit < 0:
            raise ValueError("the byte limit cannot be negative")
        try:
            data = self._entries[_zip_path(path)]
        except KeyError:
            raise FileNotFoundError(path) from None
        if len(data) > limit:
            raise PackageFileLimitError(path, f"file exceeds {limit} bytes")
        return data

    def exists(self, path: str) -> bool:
        """Return whether the normalized member is present."""
        return _zip_path(path) in self._entries

    def list(self, prefix: str = "") -> list[str]:
        """List archive paths under the requested directory."""
        start = f"{_zip_path(prefix)}/" if prefix else ""
        return sorted(name for name in self._entries if name.startswith(start))
