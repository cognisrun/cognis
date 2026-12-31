"""How instances offer packages to each other: paths, limits and the listing (spec 13.2).

The listing has the shape of the Cognis Store index. It carries no capabilities: whoever
installs a package derives them from the archive, because nobody would believe them.
"""

from __future__ import annotations

from typing import Annotated, Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field

from cognis.core.packages.store_client import IndexPackage

PACKAGES_PATH: Final = "/federation/v1/packages"

# What one answer may hold. The offering side stops there, and the asking side reads no more.
MAX_OFFER_BYTES: Final = 4 * 1024**2
MAX_OFFERED_PACKAGES: Final = 200
# The newest ones: an instance with an older Cognis may still use one before the last.
MAX_OFFERED_VERSIONS: Final = 5
MAX_DESCRIPTION_LENGTH: Final = 20_000
MAX_NOTES_LENGTH: Final = 5_000
MAX_LANGUAGES: Final = 20
# Of a version number, as text.
MAX_VERSION_LENGTH: Final = 32

# What a version's files are asked for with, below ``PACKAGES_PATH``.
ARCHIVE_TARGET: Final = PACKAGES_PATH + "/{package_id}/{version}/archive"
MEDIA_TARGET: Final = PACKAGES_PATH + "/{package_id}/{version}/media/{name}"


class OfferingPublisher(BaseModel):
    """Who offers a package, as people elsewhere may know them."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    # ``@username@host`` on the offering instance.
    handle: Annotated[str, Field(max_length=400)]
    name: Annotated[str, Field(max_length=400)]


class OfferedPackage(IndexPackage):
    """One package of the listing, with its ID on the offering instance."""

    offered_by: OfferingPublisher


class PackageListing(BaseModel):
    """The answer to ``GET /federation/v1/packages``.

    ``packages`` are :class:`OfferedPackage` documents. The receiver reads each one on its
    own, so one that it does not understand does not hide the others.
    """

    model_config = ConfigDict(extra="ignore", frozen=True)

    format: Literal[1] = 1
    packages: Annotated[list[dict[str, Any]], Field(max_length=MAX_OFFERED_PACKAGES)]
