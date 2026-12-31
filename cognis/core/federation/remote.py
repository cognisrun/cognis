"""Reading the metadata of a resource from the instance that owns it (spec section 6.5)."""

from __future__ import annotations

from cognis.core.federation.events import (
    MAX_METADATA_BYTES,
    RESOURCES_PATH,
    ResourceMetadata,
    ResourceType,
)
from cognis.core.federation.identity import (
    FederatedHandle,
    InstanceOrigin,
    origin_authority,
    parse_handle,
)
from cognis.core.federation.transport import FederationHttpClient, FederationUnreachableError
from cognis.core.federation.wire import load_json_object


class MetadataUnavailableError(Exception):
    """The owner did not answer with usable metadata. It does not mean that access ended."""

    def __init__(self, error: str, *, instance_wide: bool = False) -> None:
        """``instance_wide`` tells that other resources would fail in the same way."""
        super().__init__(error)
        self.error = error
        self.instance_wide = instance_wide


async def read_metadata(
    client: FederationHttpClient,
    origin: InstanceOrigin,
    resource_type: ResourceType,
    resource_id: str,
    *,
    reader: FederatedHandle,
) -> ResourceMetadata:
    """Ask the owner for the current state of a resource, as the local person ``reader``.

    Raises :class:`MetadataUnavailableError`. Hold no database session.
    """
    try:
        answer = await client.request(
            origin,
            "GET",
            f"{RESOURCES_PATH}/{resource_type.value}/{resource_id}",
            subject=reader,
            headers={"Accept": "application/json"},
            max_response_bytes=MAX_METADATA_BYTES,
        )
    except FederationUnreachableError:
        raise MetadataUnavailableError("unreachable", instance_wide=True) from None
    if answer.status == 404:
        # Either the resource never concerned this person, or the instance turned
        # federation off a moment ago.
        raise MetadataUnavailableError("not_found")
    if answer.status != 200:
        raise MetadataUnavailableError(f"http_{answer.status}", instance_wide=True)
    try:
        resource = ResourceMetadata.model_validate(load_json_object(answer.body))
        owner = parse_handle(resource.owner_handle)
    except ValueError:
        raise MetadataUnavailableError("invalid_metadata") from None
    # An instance speaks only for its own people.
    if owner.host != origin_authority(origin):
        raise MetadataUnavailableError("invalid_metadata")
    return resource
