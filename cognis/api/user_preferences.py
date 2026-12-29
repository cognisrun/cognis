"""Shared normalization for stored account preferences."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, get_args

from sqlalchemy.ext.asyncio import AsyncSession

from cognis.api.models import UserDisplayPreferences, UserPreferencesResponse
from cognis.store.queries import get_user_ui_state_value

USER_PREFERENCES_STATE_KEY = "ui.preferences"


def stored_preferences(preferences: UserPreferencesResponse) -> dict[str, Any]:
    """The JSON kept for ``preferences``: without ``dismissed_notices`` while there are none, and
    without ``keymap`` while it is the standard one.

    A replica of an earlier release rejects a preferences row with a key it does not know, so a
    person who changed neither keeps a row every replica can read during a rolling upgrade.
    """
    value = preferences.model_dump(mode="json")
    if not value["display"]["dismissed_notices"]:
        del value["display"]["dismissed_notices"]
    if value["display"]["keymap"] == "standard":
        del value["display"]["keymap"]
    return value


def preferences_from_state(value: dict[str, Any] | None) -> UserPreferencesResponse:
    """Read preferences without changing unknown stored theme families."""
    if not value:
        return UserPreferencesResponse()
    display = value.get("display")
    if isinstance(display, dict):
        family = UserDisplayPreferences.model_fields["theme_family"]
        if display.get("theme_family", family.default) not in get_args(family.annotation):
            value = {**value, "display": {**display, "theme_family": family.default}}
    return UserPreferencesResponse.model_validate(value)


async def theme_family_for_user(factory: Callable[[], AsyncSession], email: str | None) -> str:
    """Read only the public theme-family fallback, never the owner's appearance."""
    value = None
    if email:
        async with factory() as session:
            value = await get_user_ui_state_value(session, email, USER_PREFERENCES_STATE_KEY)
    return preferences_from_state(value).display.theme_family
