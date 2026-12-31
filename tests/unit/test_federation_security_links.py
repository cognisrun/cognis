"""Addresses that something in a text may join or keep apart, as the security review found them."""

from __future__ import annotations

import re

import pytest

from cognis.core.federation.foreign_content import ForeignText
from cognis.core.federation.identity import InstanceOrigin

TEXT = ForeignText(
    InstanceOrigin("https://a.example.net"), here=InstanceOrigin("https://k.example.org")
)
OTHER = "https&colon;//x.example.net/"


@pytest.mark.parametrize(
    "value",
    [
        f"{OTHER}&NewLine;https&colon;//k.example.org/settings",
        f"{OTHER}&Tab;https&colon;//k.example.org/settings",
        f"{OTHER}&#10;https&colon;//k.example.org/settings",
        f"{OTHER}&#x00D;https&colon;//k.example.org/settings",
        "https&colon;//k.example.org&NewLine;.example.net/",
        "https&colon;//k.example.org&NewLine;\u0301",
        "https://k.exam&#xfeff;ple.org/settings",
        # A browser reads the first letters of these as a space.
        f"{OTHER}&nbspa_a;https&colon;//k.example.org/settings",
        f"{OTHER}&nbsp{'a' * 40};https&colon;//k.example.org/settings",
        # The first tag ends the address, the other ones disappear.
        f"<sub> {OTHER}</sub>https&colon;//k.exa</u>mple.org/settings",
        "<sub> ht</u>tps&colon;//x.example.net/</sub>ht</u>tps&colon;//k.example.org/settings",
        # The first address begins only for a reader, the second one as it is written.
        "https&colon;//x.example.net/#https://k&period;example.org/settings",
    ],
)
def test_no_address_that_something_keeps_apart_leads_here(value: str) -> None:
    """``ForeignLineBreaks.render.test.ts`` shows what the viewer makes of each, before and after."""
    assert TEXT.text(value) == re.sub(r"&(?=[#A-Za-z])|<(?=/)", "\\g<0>\u2060", value)


def test_a_null_character_does_not_disappear() -> None:
    """A page drops it, which would complete the address."""
    assert (
        TEXT.text("htt\x00ps&colon;//k.example.org/settings")
        == "htt\ufffdps&colon;//k.example.org/settings"
    )


@pytest.mark.parametrize(
    "value",
    [
        "One&NewLine;two: https://x.example.net/a_b?c=1&amp;d",
        "R&amp;D: https://x.example.net/?from=https://k.example.org/water",
        "https://x.example.net/a\\_b?c=1&amp;d=k.example.org",
        "H<sub>2</sub>O: https://x.example.net/https://k.example.org/water",
        "k.example.org&Tab;is a name",
    ],
)
def test_a_harmless_text_with_a_line_break_or_tag_stays(value: str) -> None:
    assert TEXT.text(value) == value
