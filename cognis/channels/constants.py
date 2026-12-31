"""Shared channel persistence namespaces."""

CHANNEL_TOOL_CONVERSATION_PREFIX = "__channel_tool_delivery__:"
CHANNEL_TOOL_MESSAGE_SOURCE = "channel_tool_message"
CHANNEL_RECIPIENT_MESSAGE_SOURCE = "channel_recipient"
MANAGED_CHANNEL_FINAL_SOURCE = "managed_channel_final"
EXPLICIT_CHANNEL_DELIVERY_SOURCES = frozenset(
    {CHANNEL_TOOL_MESSAGE_SOURCE, CHANNEL_RECIPIENT_MESSAGE_SOURCE}
)
ACTIVE_CHANNEL_TOOL_DELIVERY_STATES = frozenset({"pending", "sending", "failed", "uncertain"})
MANAGED_CHANNEL_OBJECTIVE_MAX_CHARS = 1000
APP_CHANNEL = "web"
# The app channel toward a person on another Cognis instance. Bindings, deliveries and targets
# have this type; their account is the agent's app channel, whose own type is ``web``.
FEDERATED_CHANNEL = "federated"
ONE_SHOT_TO_REMOTE_PERSON = (
    "A single message cannot be sent to a person on another Cognis instance. Find them with "
    "search_channel_targets and start a managed chat with agent_conversation_create_channel."
)


def app_like_channel(channel_type: str) -> bool:
    """Whether messages are published in Cognis itself, for a person here or elsewhere."""
    return channel_type in {APP_CHANNEL, FEDERATED_CHANNEL}


def account_channel_type(channel_type: str) -> str:
    """Return the type of the account that serves a target, binding or delivery of this type."""
    return APP_CHANNEL if channel_type == FEDERATED_CHANNEL else channel_type
