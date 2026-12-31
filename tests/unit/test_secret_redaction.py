"""Credential redaction for program tool output: overlaps, chunking, truncation."""

from __future__ import annotations

import pytest

from cognis.guardrails_redaction import (
    SecretStreamRedactor,
    contains_secret_value,
    redact_credential_text,
    redact_secret_text,
    redact_secret_values,
)

# The end of the first credential is the start of the second.
_FIRST = "abcXYZ12"
_SECOND = "XYZ12qrs"
_TEXT = "pre abcXYZ12qrs post"


def test_overlapping_credentials_are_redacted_as_one_range() -> None:
    assert redact_secret_values(_TEXT, [_FIRST, _SECOND]) == "pre [REDACTED:secret] post"


def test_stream_split_anywhere_releases_no_credential_fragment() -> None:
    for split in range(len(_TEXT) + 1):
        redactor = SecretStreamRedactor([_FIRST, _SECOND])
        released = redactor.feed(_TEXT[:split]) + redactor.feed(_TEXT[split:]) + redactor.flush()
        assert released == "pre [REDACTED:secret] post", split


def test_a_truncated_stream_does_not_release_a_credential_prefix() -> None:
    redactor = SecretStreamRedactor([_FIRST])
    released = redactor.feed("pre abcX")

    assert released + redactor.flush(truncated=True) == "pre [REDACTED:secret]"


def test_truncation_inside_an_overlapping_credential_releases_no_fragment() -> None:
    cut = "pre abcXYZ12qr"
    redactor = SecretStreamRedactor([_FIRST, _SECOND])
    streamed = redactor.feed(cut) + redactor.flush(truncated=True)

    assert streamed == "pre [REDACTED:secret]"
    assert redact_secret_text(cut, [_FIRST, _SECOND], truncated=True) == "pre [REDACTED:secret]"


def test_a_credential_equal_to_the_placeholder_is_still_detected() -> None:
    assert contains_secret_value({"note": "[REDACTED:secret]"}, ["[REDACTED:secret]"])
    assert contains_secret_value([84213977], ["84213977"])
    assert not contains_secret_value({"note": "nothing"}, ["84213977"])


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "Incorrect API key provided: sk-proj-synthetic0000000001.",
            "Incorrect API key provided: *.",
        ),
        ('{"x-api-key": "synthetic", "model": "m"}', '{"x-api-key": "*", "model": "m"}'),
        ('{\\"api_key\\": \\"synthetic\\"}', '{\\"api_key\\": \\"*\\"}'),
        ("Authorization: Bearer synthetic, rejected", "Authorization: *, rejected"),
        ("got Bearer synthetic-0001 here", "got Bearer * here"),
        ("see https://alice:pw@example.org/v1", "see https://*@example.org/v1"),
        ("max_tokens: 300000 > 200000, basic information", None),
    ],
)
def test_only_what_looks_like_a_credential_leaves_a_message(
    text: str, expected: str | None
) -> None:
    shown = text if expected is None else expected.replace("*", "[REDACTED:secret]")
    assert redact_credential_text(text) == shown
