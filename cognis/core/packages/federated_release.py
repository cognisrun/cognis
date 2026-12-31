"""A package of another Cognis instance as a package of this one (spec 08, section 13.2).

Package IDs are unique only within an instance: ``local.alice.notes`` exists here and
there. A package from elsewhere therefore gets an ID of its own here, ``fed.<hash>``, made
from the instance's origin and the ID there. Neither Cognis Store nor a person here can
publish under ``fed``.

The archive is written again with this ID (:func:`adapt_archive`), wherever the package
names itself: the manifest, its own file labels and its own skills. So everything that this
instance keeps by package ID (skills, labels, setups, releases) stays apart from the package
of the same name here, and the validator judges exactly what will run. The bytes that the
other instance sent are checked against its listing before any of this.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final, Literal

from packaging.version import Version
from pydantic import BaseModel, ConfigDict

from cognis import __version__ as COGNIS_VERSION
from cognis.api.package_models import StoreCapability
from cognis.core.federation.identity import InstanceOrigin
from cognis.core.federation.package_api import MAX_VERSION_LENGTH
from cognis.core.federation.text import MAX_NAME_LENGTH, clean_line
from cognis.core.packages.files import (
    MAX_ENTRY_BYTES,
    PackageFileError,
    ZipPackageFiles,
    pack_archive,
)
from cognis.core.packages.manifest import MANIFEST_FILENAME
from cognis.core.packages.planner import PackageError
from cognis.core.packages.references import purpose_namespace

# Reserved in ``store_client.RESERVED_PUBLISHERS`` and never given to a person here
# (``releases.publisher_id_of``).
FEDERATED_PUBLISHER: Final = "fed"
_FEDERATED_ID = re.compile(rf"{FEDERATED_PUBLISHER}\.[a-z2-7]{{32}}")
# What a person publishes on an instance, and so all that it can offer.
OFFERED_ID: Final = re.compile(r"local\.[a-z0-9-]+\.[a-z0-9-]+")
MAX_ID_LENGTH: Final = 128
# Pictures, whose digests the listing names and which hold no reference to the package.
_PICTURES = ("media/", "images/")


class RemoteSource(BaseModel):
    """Where a fetched release came from (``package_versions.remote_source``)."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    origin: InstanceOrigin
    # The package's ID and the archive's SHA-256 there. ``release_digest`` of the row is the
    # SHA-256 of what is stored here.
    package_id: str
    release_digest: str
    publisher_name: str
    publisher_handle: str


def federated_package_id(origin: InstanceOrigin, package_id: str) -> str:
    """The ID here of a package of another instance.

    160 bits of SHA-256, so nobody finds an ID there that collides with somebody else's
    package. A short ID also leaves room for the names of the package's file labels.
    """
    digest = hashlib.sha256(f"{origin}\n{package_id}".encode()).digest()[:20]
    return f"{FEDERATED_PUBLISHER}.{base64.b32encode(digest).decode().lower()}"


def is_federated(package_id: str) -> bool:
    """Whether a package came, or would come, from another instance."""
    return _FEDERATED_ID.fullmatch(package_id) is not None


@dataclass(frozen=True)
class AdaptedRelease:
    """A release of another instance, ready to be stored here, and what it can do.

    Everything about it comes from the archive, judged by this instance.
    """

    data: bytes
    manifest: dict[str, Any]
    capabilities: list[StoreCapability]
    executable: bool
    requires_cognis: str | None

    @property
    def install_blocked(self) -> Literal["requires_cognis"] | None:
        """Why this Cognis cannot install it, if it cannot."""
        needed = self.requires_cognis
        if needed is not None and Version(needed) > Version(COGNIS_VERSION):
            return "requires_cognis"
        return None


def unusable(report: dict[str, Any] | None = None) -> PackageError:
    """The refusal of a release that breaks a rule of this Cognis."""
    return PackageError(
        422,
        "validation_failed",
        "This version of the app can't be used with this Cognis. "
        "Ask its publisher for a newer version.",
        details={"report": report} if report is not None else None,
    )


def adapt_release(data: bytes, *, remote_id: str, local_id: str, version: str) -> AdaptedRelease:
    """Give a verified archive its ID here and judge it with this instance's rules (blocking).

    Raises :class:`PackageError`: 409 ``store_mismatch`` for an archive of another package
    or version than the one that was listed, 422 ``validation_failed`` for one that the
    validator refuses. Nothing of the archive runs.
    """
    from cognis.core.packages.validate import validate_archive

    try:
        files = ZipPackageFiles(data)
        manifest = json.loads(files.read_text(MANIFEST_FILENAME))
    except (PackageFileError, OSError, ValueError, RecursionError) as exc:
        raise unusable() from exc
    if not isinstance(manifest, dict) or len(str(manifest.get("requires_cognis"))) > (
        MAX_VERSION_LENGTH
    ):
        raise unusable()
    if (manifest.get("id"), manifest.get("version")) != (remote_id, version):
        raise PackageError(
            409, "store_mismatch", "The app doesn't match what the other Cognis listed."
        )
    try:
        adapted = adapt_archive(files, remote_id=remote_id, local_id=local_id)
    except (ValueError, RecursionError) as exc:
        raise unusable() from exc
    report = validate_archive(adapted, publisher=FEDERATED_PUBLISHER)
    if not report.ok or (report.package_id, report.version) != (local_id, version):
        raise unusable(report.model_dump(mode="json"))
    stored: dict[str, Any] = json.loads(ZipPackageFiles(adapted).read_text(MANIFEST_FILENAME))
    return AdaptedRelease(
        data=adapted,
        manifest=stored,
        capabilities=report.capabilities,
        executable=report.executable,
        requires_cognis=stored.get("requires_cognis"),
    )


def adapt_archive(files: ZipPackageFiles, *, remote_id: str, local_id: str) -> bytes:
    """The archive with ``local_id`` in place of ``remote_id``, packed deterministically.

    Every text file is adapted, those of the nested skills too: a program names the file
    labels of its package in its code. Pictures and other binary files stay as they are.
    """
    renamed = _renaming(remote_id, local_id)
    entries: dict[str, bytes] = {}
    for path in files.list():
        content = files.read_bytes(path, MAX_ENTRY_BYTES)
        if path in files.skill_archives:
            content = pack_archive(_adapted(files.skill_archives[path], renamed))
        elif path == MANIFEST_FILENAME:
            content = _adapted_manifest(renamed(content), local_id)
        elif path.startswith("locales/"):
            content = _adapted_catalog(renamed(content))
        elif not path.startswith(_PICTURES):
            content = renamed(content)
        entries[path] = content
    return pack_archive(entries)


def _adapted(entries: Mapping[str, bytes], renamed: Callable[[bytes], bytes]) -> dict[str, bytes]:
    return {path: renamed(content) for path, content in entries.items()}


def _renaming(remote_id: str, local_id: str) -> Callable[[bytes], bytes]:
    """Replace the ID, and the label namespace made from it, where they stand on their own.

    ``local.alice.notes`` is not part of ``local.alice.notes-old``, nor
    ``local__alice__notes`` of ``local__alice__notes_old``: those are other packages.
    """
    rules = [(re.compile(rf"(?<![A-Za-z0-9_-]){re.escape(remote_id)}(?![A-Za-z0-9_-])"), local_id)]
    namespace, own = purpose_namespace(remote_id), purpose_namespace(local_id)
    if namespace is not None and own is not None:
        rules.append(
            (
                re.compile(rf"(?<![A-Za-z0-9_]){re.escape(namespace)}(?=__|(?![A-Za-z0-9_]))"),
                own,
            )
        )

    def rename(content: bytes) -> bytes:
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            return content
        for pattern, replacement in rules:
            text = pattern.sub(replacement, text)
        return text.encode("utf-8")

    return rename


def _line(value: Any, limit: int) -> Any:
    return clean_line(value, limit) if isinstance(value, str) else value


def _adapted_manifest(content: bytes, local_id: str) -> bytes:
    """The manifest with its identity here, and with names that cannot pretend another one."""
    manifest = json.loads(content)
    manifest["id"], manifest["publisher"] = local_id, FEDERATED_PUBLISHER
    manifest["name"] = _line(manifest.get("name"), MAX_NAME_LENGTH) or "App"
    manifest["summary"] = _line(manifest.get("summary"), 500)
    if isinstance(store := manifest.get("store"), dict):
        store["tagline"] = _line(store.get("tagline"), 80)
    return _dump(manifest)


def _adapted_catalog(content: bytes) -> bytes:
    """A translation whose listing texts are cleaned like those of the manifest."""
    texts = json.loads(content)
    if not isinstance(texts, dict):
        return content
    return _dump(
        {
            key: _line(text, MAX_NAME_LENGTH if key == "store.name" else 500)
            if key.startswith("store.")
            else text
            for key, text in texts.items()
        }
    )


def _dump(value: Any) -> bytes:
    return (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode()
