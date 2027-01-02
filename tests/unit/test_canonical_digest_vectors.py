"""Cognis computes the canonical digests Intaris checks, on shared vectors.

``tests/fixtures/intaris_canonical_digest_vectors.json`` is copied unchanged
from Intaris (``tests/canonical_digest_vectors.json``). Each canonical text was
written by hand; the expected SHA-256 is over those bytes, not the output of
either implementation. Call facts and their arguments are bound with this
digest (``controller_context.call_facts``).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from cognis.core.workflow_step_scope import canonical_digest

_VECTORS = json.loads(
    (Path(__file__).parents[1] / "fixtures" / "intaris_canonical_digest_vectors.json").read_text(
        "utf-8"
    )
)["vectors"]


@pytest.mark.parametrize("vector", _VECTORS, ids=[v["name"] for v in _VECTORS])
def test_cognis_digest_matches_the_intaris_vector(vector: dict) -> None:
    assert hashlib.sha256(vector["canonical"].encode()).hexdigest() == vector["sha256"]
    assert canonical_digest(vector["value"]) == vector["sha256"]
