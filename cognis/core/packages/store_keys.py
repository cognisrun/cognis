"""Public keys that sign the Cognis Store index (C1).

An index is valid when any of its signatures verifies with any key here.
Rotation: add the new key in a Cognis release, sign with both, later drop the
old one. The private keys never leave the store's CI.
"""

from __future__ import annotations

# key_id -> base64 raw Ed25519 public key
OFFICIAL_STORE_KEYS: dict[str, str] = {
    "store-2026": "UxSozlmSdkybp9b3OW7xSffqT9kEWw0amGIdyDK+/VY=",
}
